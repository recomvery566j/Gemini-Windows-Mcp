"""Session-bound working memory ledger & background-compaction sentinel.

Provides a lightweight, anti-compaction working-memory protocol for opaque-context
hosts (such as Gemini Web):
1. Binds a deterministic Markdown ledger file per conversation (`.mcp_sessions/<key>.md`)
   split into a bounded hot `## SNAPSHOT` (<= 1,500 chars) and an append-only `## LEDGER`.
2. Injects a tiny (~120-char) `<session_ledger_head ... />` sentinel on turn boundaries,
   periodic tool calls, or large output volume so the model can verify in O(1) whether
   background compaction happened—skipping full reads when memory matches, and reading
   `SNAPSHOT` on demand when keys/rev drift.
3. Blocks destructive `write_file(mode="overwrite")` calls that would drop existing
   `## LEDGER` entries (preventing an amnesiac compressed model from wiping history).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

LOG = logging.getLogger("pc-work-mcp.ledger")

DEFAULT_LEDGER_DIR_NAME = ".mcp_sessions"
DEFAULT_LEDGER_TURN_GAP_SEC = 12.0
DEFAULT_LEDGER_INJECT_EVERY_CALLS = 8
DEFAULT_LEDGER_INJECT_EVERY_OUTPUT_CHARS = 32000
DEFAULT_LEDGER_MAX_SNAPSHOT_CHARS = 1500
DEFAULT_LEDGER_MAX_RECENT_KEYS = 5
DEFAULT_LEDGER_MAX_KEYS_CHARS = 140

_SAFE_KEY_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_META_COMMENT_RE = re.compile(r"<!--\s*ledger\s*:(.*?)-->", re.IGNORECASE | re.DOTALL)
_REV_RE = re.compile(r"\brev\s*=\s*(\d+)", re.IGNORECASE)
_KEYS_RE = re.compile(r"\bkeys\s*=\s*(.+)$", re.IGNORECASE)
_SECTION_RE = re.compile(r"^##\s+(SNAPSHOT|LEDGER)\b.*$", re.IGNORECASE | re.MULTILINE)
_BULLET_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+\.\s+)(.+)$")


def _clip(text: str, limit: int) -> str:
    clean = " ".join(str(text or "").strip().split())
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)] + "…"


def _escape_attr(text: str) -> str:
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _read_text_best_effort(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_sections(text: str) -> tuple[str, str]:
    """Return (snapshot_body, ledger_body) from Markdown text."""
    matches = list(_SECTION_RE.finditer(text or ""))
    snapshot_body = ""
    ledger_body = ""
    for idx, m in enumerate(matches):
        name = m.group(1).upper()
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        if name == "SNAPSHOT" and not snapshot_body:
            snapshot_body = body
        elif name == "LEDGER":
            ledger_body = (ledger_body + "\n" + body).strip() if ledger_body else body
    return snapshot_body, ledger_body


def _extract_ledger_entries(ledger_body: str) -> list[str]:
    entries: list[str] = []
    for raw_line in (ledger_body or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("<!--"):
            continue
        m = _BULLET_RE.match(line)
        if m:
            entries.append(m.group(1).strip())
        elif line.startswith("### "):
            entries.append(line[4:].strip())
    return entries


def _normalize_entry(line: str) -> str:
    return " ".join(str(line or "").strip().split())


class SessionLedgerManager:
    """Tracks per-conversation working-memory ledgers and emits compaction sentinels."""

    def __init__(self, cfg: dict[str, Any] | None = None):
        lcfg = (cfg or {}).get("session_ledger") or {}
        self.enabled = bool(lcfg.get("enabled", True))
        raw_dir = str(lcfg.get("dir_name") or DEFAULT_LEDGER_DIR_NAME).strip().strip("\\/")
        self.dir_name = _SAFE_KEY_RE.sub("_", raw_dir) or DEFAULT_LEDGER_DIR_NAME
        self.turn_gap_sec = max(1.0, float(lcfg.get("turn_gap_sec", DEFAULT_LEDGER_TURN_GAP_SEC)))
        self.inject_every_calls = max(0, int(lcfg.get("inject_every_calls", DEFAULT_LEDGER_INJECT_EVERY_CALLS)))
        self.inject_every_output_chars = max(
            0, int(lcfg.get("inject_every_output_chars", DEFAULT_LEDGER_INJECT_EVERY_OUTPUT_CHARS))
        )
        self.max_snapshot_chars = max(
            400, int(lcfg.get("max_snapshot_chars", DEFAULT_LEDGER_MAX_SNAPSHOT_CHARS))
        )
        self.max_recent_keys = max(1, min(int(lcfg.get("max_recent_keys", DEFAULT_LEDGER_MAX_RECENT_KEYS)), 10))
        self.max_keys_chars = max(40, min(int(lcfg.get("max_keys_chars", DEFAULT_LEDGER_MAX_KEYS_CHARS)), 300))

        self.lock = threading.Lock()
        self.sessions: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _file_stem(*, cid: str | None = None, tab_id: str | None = None, mcp_session_id: str | None = None) -> str:
        c = str(cid or "").strip()
        if c:
            return "cid-" + _SAFE_KEY_RE.sub("_", c)[:96]
        t = str(tab_id or "").strip()
        if t:
            return "tab-" + _SAFE_KEY_RE.sub("_", t)[:96]
        m = str(mcp_session_id or "").strip()
        if m:
            return "mcp-" + _SAFE_KEY_RE.sub("_", m)[:96]
        return "default"

    def resolve_ledger_path(
        self,
        active_ws: Path,
        *,
        cid: str | None = None,
        tab_id: str | None = None,
        mcp_session_id: str | None = None,
    ) -> Path:
        root = Path(active_ws).resolve(strict=False)
        stem = self._file_stem(cid=cid, tab_id=tab_id, mcp_session_id=mcp_session_id)
        return root / self.dir_name / f"{stem}.md"

    def is_ledger_path(self, target_path: Path) -> bool:
        p = Path(target_path).resolve(strict=False)
        return p.parent.name.lower() == self.dir_name.lower() and p.suffix.lower() == ".md"

    def bind_tab_to_conversation(
        self,
        tab_id: str,
        cid: str | None,
        *,
        active_ws: Path | None = None,
    ) -> None:
        tid = str(tab_id or "").strip()
        clean_cid = str(cid or "").strip() or None
        if not tid:
            return
        old_key = f"tab:{tid}"
        with self.lock:
            old_st = self.sessions.pop(old_key, None)
            if clean_cid and old_st is not None:
                new_key = f"cid:{clean_cid}"
                if new_key not in self.sessions:
                    old_st["session_key"] = new_key
                    self.sessions[new_key] = old_st

        if clean_cid and active_ws is not None:
            try:
                old_file = self.resolve_ledger_path(active_ws, tab_id=tid)
                new_file = self.resolve_ledger_path(active_ws, cid=clean_cid)
                if old_file.is_file() and not new_file.exists():
                    new_file.parent.mkdir(parents=True, exist_ok=True)
                    old_file.replace(new_file)
                    LOG.info("migrated session ledger %s -> %s", old_file.name, new_file.name)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("failed to migrate tab ledger %s -> %s: %s", tid, clean_cid, exc)

    def inspect_file(self, path: Path) -> dict[str, Any]:
        p = Path(path).resolve(strict=False)
        if not p.is_file():
            return {
                "exists": False,
                "path": str(p),
                "rev": 0,
                "entries": 0,
                "snapshot_chars": 0,
                "total_chars": 0,
                "sha256_prefix": "",
                "recent_keys": "",
                "mtime": 0.0,
            }
        try:
            text = _read_text_best_effort(p)
            mtime = p.stat().st_mtime
        except OSError:
            return {
                "exists": False,
                "path": str(p),
                "rev": 0,
                "entries": 0,
                "snapshot_chars": 0,
                "total_chars": 0,
                "sha256_prefix": "",
                "recent_keys": "",
                "mtime": 0.0,
            }

        sha_prefix = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:12]
        snapshot_body, ledger_body = _extract_sections(text)
        entries = _extract_ledger_entries(ledger_body)

        rev = 0
        keys_str = ""
        meta_m = _META_COMMENT_RE.search(text[:2048])
        if meta_m:
            meta_inner = meta_m.group(1).strip()
            rev_m = _REV_RE.search(meta_inner)
            if rev_m:
                rev = int(rev_m.group(1))
            keys_m = _KEYS_RE.search(meta_inner)
            if keys_m:
                keys_str = _clip(keys_m.group(1).strip().strip("|").strip(), self.max_keys_chars)

        if rev <= 0:
            rev = len(entries) if entries else (1 if text.strip() else 0)

        if not keys_str:
            if entries:
                tail = entries[-self.max_recent_keys :]
                short_items = [_clip(item, 32) for item in tail]
                keys_str = _clip(" | ".join(short_items), self.max_keys_chars)
            elif snapshot_body:
                first_lines = [ln.strip("-*# ") for ln in snapshot_body.splitlines() if ln.strip()][:3]
                keys_str = _clip(" | ".join(first_lines), self.max_keys_chars)

        return {
            "exists": True,
            "path": str(p),
            "rev": rev,
            "entries": len(entries),
            "snapshot_chars": len(snapshot_body),
            "total_chars": len(text),
            "sha256_prefix": sha_prefix,
            "recent_keys": keys_str,
            "mtime": mtime,
        }

    def guard_overwrite(self, target_path: Path, new_content: str) -> str | None:
        """Prevent amnesiac overwrite from dropping existing ## LEDGER entries.

        Returns None if allowed, or an error/recovery message if blocked.
        """
        if not self.enabled or not self.is_ledger_path(target_path):
            return None
        p = Path(target_path).resolve(strict=False)
        if not p.is_file():
            return None

        try:
            old_text = _read_text_best_effort(p)
        except OSError:
            return None

        _, old_ledger_body = _extract_sections(old_text)
        old_entries = _extract_ledger_entries(old_ledger_body)
        if not old_entries:
            return None

        _, new_ledger_body = _extract_sections(new_content or "")
        new_entries = _extract_ledger_entries(new_ledger_body)

        old_norm = {_normalize_entry(e) for e in old_entries}
        new_norm = {_normalize_entry(e) for e in new_entries}
        missing = old_norm - new_norm
        if not missing:
            return None

        return (
            f"已拦截对会话工作账本的破坏性覆写（{p}）：原文件包含 {len(old_entries)} 条 ## LEDGER 历史记录，"
            f"本次 overwrite 会丢失其中 {len(missing)} 条（疑似上下文已遭后台压缩导致记忆残缺）。"
            f"请先调用 read_file 读取 {p} 恢复完整上下文；之后仅通过 edit_file 更新顶部 ## SNAPSHOT，"
            f"或通过 write_file(mode='append') 向底部 ## LEDGER 追加新条目。"
        )

    def _rel_display_path(self, ledger_path: Path, active_ws: Path) -> str:
        try:
            rel = ledger_path.relative_to(Path(active_ws).resolve(strict=False))
            return rel.as_posix()
        except ValueError:
            return str(ledger_path)

    def build_rules_protocol_block(
        self,
        *,
        active_ws: Path,
        cid: str | None = None,
        tab_id: str | None = None,
        mcp_session_id: str | None = None,
    ) -> str:
        """Compact protocol block attached alongside <workspace_rules> injections."""
        if not self.enabled:
            return ""
        lpath = self.resolve_ledger_path(active_ws, cid=cid, tab_id=tab_id, mcp_session_id=mcp_session_id)
        info = self.inspect_file(lpath)
        rel_path = self._rel_display_path(lpath, active_ws)
        attrs = [
            f'path="{_escape_attr(rel_path)}"',
            f'exists="{str(info["exists"]).lower()}"',
            f'rev="{info["rev"]}"',
            f'entries="{info["entries"]}"',
            f'max_snapshot_chars="{self.max_snapshot_chars}"',
        ]
        if info["recent_keys"]:
            attrs.append(f'recent_keys="{_escape_attr(info["recent_keys"])}"')
        return (
            f"<session_ledger_protocol {' '.join(attrs)}>\n"
            "【会话工作账本与防压缩协议】\n"
            f"1. 本会话绑定账本路径：{rel_path}（结构：顶部 <!-- ledger: rev=N | keys=关键词1 | 关键词2 --> + "
            f"## SNAPSHOT 热状态 ≤{self.max_snapshot_chars} 字 + 底部 ## LEDGER 只追加事实流水）。\n"
            "2. 写入节流：纯闲聊回合不写；仅在产生代码改动、关键发现、已定决策或跨轮待办的回合结束前更新——"
            "平时只用 write_file(mode='append') 向 ## LEDGER 追加 3~5 行（格式 `- [R{N}] ...`），"
            "仅在决策变更或每 5~8 轮用 edit_file 整理顶部 ## SNAPSHOT 与 ledger 注释行（严禁覆盖删除 ## LEDGER）。\n"
            "3. 零浪费自检：收到 <session_ledger_head> 时对照 rev 与 recent_keys——记忆完全吻合则跳过读取；"
            "若出现陌生关键词或进度落后，说明已遭后台压缩，请先 read_file 读取顶部 SNAPSHOT（必要时 grep_search 查 LEDGER）恢复上下文。\n"
            "</session_ledger_protocol>"
        )

    def maybe_build_sentinel(
        self,
        *,
        session_key: str,
        active_ws: Path,
        cid: str | None = None,
        tab_id: str | None = None,
        mcp_session_id: str | None = None,
        tool_name: str = "",
        touched_path: Path | None = None,
        output_chars: int = 0,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None

        ts = float(now) if now is not None else time.time()
        lpath = self.resolve_ledger_path(active_ws, cid=cid, tab_id=tab_id, mcp_session_id=mcp_session_id)
        info = self.inspect_file(lpath)
        is_self_write = (
            tool_name in ("write_file", "edit_file")
            and touched_path is not None
            and os.path.normcase(str(Path(touched_path).resolve(strict=False)))
            == os.path.normcase(str(lpath.resolve(strict=False)))
        )

        with self.lock:
            st = self.sessions.get(session_key)
            if st is None:
                st = {
                    "session_key": session_key,
                    "last_seen_sha": "",
                    "last_call_at": 0.0,
                    "last_injected_at": 0.0,
                    "last_reason": "",
                    "calls_since_inject": 0,
                    "output_chars_since_inject": 0,
                    "total_sentinels": 0,
                }
                self.sessions[session_key] = st

            prev_call_at = float(st["last_call_at"])
            st["last_call_at"] = ts

            if not info["exists"]:
                st["last_seen_sha"] = ""
                return None

            cur_sha = info["sha256_prefix"]
            if is_self_write:
                # Agent just updated the ledger itself; sync baseline quietly without echoing back.
                st["last_seen_sha"] = cur_sha
                st["calls_since_inject"] = 0
                st["output_chars_since_inject"] = 0
                return None

            reason = ""
            if not st["last_seen_sha"]:
                reason = "initial"
            elif prev_call_at > 0 and (ts - prev_call_at) >= self.turn_gap_sec:
                reason = "turn_start"
            elif cur_sha != st["last_seen_sha"]:
                reason = "ledger_changed"
            else:
                st["calls_since_inject"] += 1
                st["output_chars_since_inject"] += max(0, int(output_chars or 0))
                if self.inject_every_calls > 0 and st["calls_since_inject"] >= self.inject_every_calls:
                    reason = "periodic_calls"
                elif (
                    self.inject_every_output_chars > 0
                    and st["output_chars_since_inject"] >= self.inject_every_output_chars
                ):
                    reason = "output_volume"

            if not reason:
                return None

            st["last_seen_sha"] = cur_sha
            st["last_injected_at"] = ts
            st["last_reason"] = reason
            st["calls_since_inject"] = 0
            st["output_chars_since_inject"] = 0
            st["total_sentinels"] += 1

        rel_path = self._rel_display_path(lpath, active_ws)
        cid_label = str(cid or tab_id or session_key)
        attrs = [
            f'reason="{reason}"',
            f'session="{_escape_attr(cid_label)}"',
            f'rev="{info["rev"]}"',
            f'entries="{info["entries"]}"',
            f'sha="{info["sha256_prefix"]}"',
            f'snapshot_chars="{info["snapshot_chars"]}"',
            f'path="{_escape_attr(rel_path)}"',
        ]
        if info["recent_keys"]:
            attrs.append(f'recent_keys="{_escape_attr(info["recent_keys"])}"')
        text = (
            f"<session_ledger_head {' '.join(attrs)} "
            'hint="若 rev/recent_keys 与当前记忆一致则跳过读取；若陌生或进度落后说明已遭后台压缩，请先 read_file 顶部 SNAPSHOT 恢复" />'
        )
        return {
            "reason": reason,
            "text": text,
            "rev": info["rev"],
            "entries": info["entries"],
            "sha256_prefix": info["sha256_prefix"],
            "path": str(lpath),
        }

    def peek_status(
        self,
        *,
        session_key: str = "default",
        active_ws: Path,
        cid: str | None = None,
        tab_id: str | None = None,
        mcp_session_id: str | None = None,
    ) -> dict[str, Any]:
        lpath = self.resolve_ledger_path(active_ws, cid=cid, tab_id=tab_id, mcp_session_id=mcp_session_id)
        info = self.inspect_file(lpath)
        with self.lock:
            st = dict(self.sessions.get(session_key) or {})
        return {
            "enabled": self.enabled,
            "dir_name": self.dir_name,
            "ledger_path": info["path"],
            "rel_path": self._rel_display_path(lpath, active_ws),
            "exists": info["exists"],
            "rev": info["rev"],
            "entries": info["entries"],
            "snapshot_chars": info["snapshot_chars"],
            "max_snapshot_chars": self.max_snapshot_chars,
            "sha256_prefix": info["sha256_prefix"],
            "recent_keys": info["recent_keys"],
            "turn_gap_sec": self.turn_gap_sec,
            "inject_every_calls": self.inject_every_calls,
            "inject_every_output_chars": self.inject_every_output_chars,
            "total_sentinels": int(st.get("total_sentinels", 0)),
            "last_reason": st.get("last_reason", ""),
        }
