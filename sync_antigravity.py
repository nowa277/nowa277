"""Refresh cache/antigravity_stats.json from local Antigravity transcript logs."""
import json
import os
from datetime import datetime
from pathlib import Path

APPDATA = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
AGY_BASE = APPDATA / "AGY Lab" / "gemini" / "agy-lab"
BRAIN = AGY_BASE / "brain"
PLUGINS = APPDATA / "AGY Lab" / "gemini" / "config" / "plugins"
MCP = AGY_BASE / "mcp"


def main():
    tfiles = list(BRAIN.glob("*/.system_generated/logs/transcript.jsonl"))
    total_in = total_out = total_cache = total_turns = total_tools = 0
    for tf in tfiles:
        try:
            with tf.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    it = obj.get("input_tokens")
                    ot = obj.get("output_tokens")
                    ct = obj.get("cache_read_tokens")
                    if isinstance(it, (int, float)):
                        total_in += int(it)
                    if isinstance(ot, (int, float)):
                        total_out += int(ot)
                    if isinstance(ct, (int, float)):
                        total_cache += int(ct)
                    if obj.get("type") in ("assistant", "model") or ot:
                        total_turns += 1
                    tc = obj.get("tool_calls")
                    if isinstance(tc, list):
                        total_tools += len(tc)
        except Exception:
            pass

    stats = {
        "conversations": len([p for p in BRAIN.iterdir() if p.is_dir()]),
        "model_turns": total_turns,
        "tool_calls": total_tools,
        "input_tokens": total_in,
        "output_tokens": total_out,
        "cache_read_tokens": total_cache,
        "total_tokens": total_in + total_out + total_cache,
        "cache_hit_rate": round(100.0 * total_cache / max(1, total_in + total_cache), 1),
        "plugins": len([p for p in PLUGINS.iterdir() if p.is_dir()]) if PLUGINS.exists() else 0,
        "mcp_servers": len([p for p in MCP.iterdir() if p.is_dir()]) if MCP.exists() else 0,
        "updated_at": datetime.now().strftime("%Y-%m-%d"),
    }
    out = Path("cache/antigravity_stats.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(stats, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Updated", out, "->", json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()
