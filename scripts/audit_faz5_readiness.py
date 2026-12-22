"""Faz 5: Salt-Okunur Canliya Gecis Dayaniklilik ve RiskManager/Coordinator Parite Denetimi."""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

import yaml

from src.observability.fingerprint import build_fingerprint

ROOT = Path.cwd()
REPORT_PATH = ROOT / "reports/faz5_readiness_audit.md"


def _git_short_status() -> str:
    try:
        out = subprocess.check_output(["git", "status", "-s"], cwd=ROOT, text=True, stderr=subprocess.DEVNULL)
        return out.strip() or "(temiz)"
    except Exception as ex:
        return f"(git okunamadi: {ex})"


def _list_ast_symbols(py_path: Path) -> list[str]:
    try:
        tree = ast.parse(py_path.read_text(encoding="utf-8-sig"))
    except Exception as ex:
        return [f"PARSE_ERR: {ex}"]
    items: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            items.append(f"class {node.name} ({len(methods)} metot): {', '.join(methods[:18])}" + (" ..." if len(methods) > 18 else ""))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            items.append(f"def {node.name}()")
    return items


def _scan_keywords(src_root: Path, pattern_map: dict[str, str]) -> dict[str, list[str]]:
    results: dict[str, list[str]] = {k: [] for k in pattern_map}
    py_files = sorted(src_root.rglob("*.py"))
    for pf in py_files:
        rel = pf.relative_to(ROOT).as_posix()
        try:
            lines = pf.read_text(encoding="utf-8-sig").splitlines()
        except Exception:
            continue
        for key, pat in pattern_map.items():
            rx = re.compile(pat, re.IGNORECASE)
            hits = []
            for idx, ln in enumerate(lines, 1):
                stripped = ln.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if rx.search(stripped):
                    hits.append(f"L{idx}: {stripped[:110]}")
                    if len(hits) >= 4:
                        break
            if hits:
                results[key].append(f"  - {rel}\n" + "\n".join(f"      {h}" for h in hits))
    return results


def _extract_runner_risk_calls(runner_path: Path) -> list[str]:
    if not runner_path.exists():
        return ["runner.py bulunamadi"]
    lines = runner_path.read_text(encoding="utf-8-sig").splitlines()
    rx = re.compile(
        r"(risk_manager|coordinator|evaluate_portfolio|evaluate_trade|uni_p2_paper|mean_rev_allowed|kill_switch|reconcil|dry_run|broker)",
        re.IGNORECASE,
    )
    out = []
    for idx, ln in enumerate(lines, 1):
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        if rx.search(s):
            out.append(f"  L{idx:4d}: {s[:120]}")
    return out[:60]


def main() -> None:
    fp_s = build_fingerprint("config/strategy.yaml")
    fp_t = build_fingerprint("config/settings.yaml")
    fp_a = build_fingerprint("config/assets.yaml")

    lines: list[str] = [
        "# FAZ 5 ? CANLIYA GECIS & RISKMANAGER/COORDINATOR PARITE DENETIM RAPORU",
        f"git_sha={fp_s.git_sha} | strat:{fp_s.config_hash}|set:{fp_t.config_hash}|ast:{fp_a.config_hash}",
        "",
        "## 1. GIT DURUMU (KISA)",
        "```text",
        _git_short_status(),
        "```",
        "",
        "## 2. CONFIG RISK / EXECUTION / UNI_P2 BLOKLARI",
    ]

    for cfg_rel, keys in (
        ("config/settings.yaml", ("risk", "paper_trading", "execution", "live_trading", "portfolio", "coordinator", "monitoring", "watchdog")),
        ("config/strategy.yaml", ("uni_p2_paper_execution", "portfolio_coordinator", "coordinator", "risk", "cooldown")),
    ):
        p = ROOT / cfg_rel
        data = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
        lines.append(f"### {cfg_rel} (Kok anahtarlar: {list(data.keys())})")
        for k in keys:
            if k in data:
                lines.append(f"**{k}:**")
                lines.append("```yaml")
                lines.append(yaml.safe_dump(data[k], sort_keys=False, allow_unicode=True).strip())
                lines.append("```")

    lines.append("\n## 3. RISK / EXECUTION / MONITORING / DATA MIMARI HARITASI (AST)")
    for folder in ("src/risk", "src/execution", "src/monitoring", "src/data"):
        fpath = ROOT / folder
        if not fpath.exists():
            continue
        lines.append(f"### {folder}/")
        for pf in sorted(fpath.glob("*.py")):
            if pf.name == "__init__.py":
                continue
            n_lines = len(pf.read_text(encoding="utf-8-sig").splitlines())
            lines.append(f"- **{pf.name}** ({n_lines} satir)")
            for sym in _list_ast_symbols(pf):
                lines.append(f"    - {sym}")

    lines.append("\n## 4. RUNNER.PY ICINDE RISKMANAGER / COORDINATOR / BROKER CAGRI AKISI")
    lines.append("```text")
    lines.extend(_extract_runner_risk_calls(ROOT / "src/execution/runner.py"))
    lines.append("```")

    lines.append("\n## 5. FAZ 5 KRITIK DAYANIKLILIK MEKANIZMALARI TARAMASI (src/)")
    patterns = {
        "A_PARTIAL_FILL": r"(partial_fill|partially_filled|executed_qty|executedQty|cumQty|filled_qty|remaining_qty)",
        "B_SL_TP_RECONCILIATION": r"(reconcil|orphan|reduce_only|reduceOnly|STOP_MARKET|TAKE_PROFIT_MARKET|sync_positions|cancel_all)",
        "C_LIVE_ORDER_CLIENT": r"(create_order|place_order|new_order|/fapi/v1/order|futures_create_order|live_broker|binance_broker)",
        "D_WEBSOCKET_RECOVERY": r"(websocket|websockets|ws_url|reconnect|backfill|gap_fill|stream)",
        "E_RESTART_STATE_RECOVERY": r"(load_state|restore_state|recover|pending_orders|open_positions|sqlite|checkpoint)",
        "F_KILL_SWITCH_AND_DRY_RUN": r"(KILL_SWITCH|kill_switch|dry_run|DRY_RUN|max_daily_loss|circuit_breaker)",
    }
    scan = _scan_keywords(ROOT / "src", patterns)
    for k, hits in scan.items():
        lines.append(f"### {k} (Eslesen dosya: {len(hits)})")
        if hits:
            lines.extend(hits[:8])
        else:
            lines.append("  - [YOK] Aktif kaynak kodda eslesme bulunamadi.")

    txt = "\n".join(lines) + "\n"
    REPORT_PATH.write_text(txt, encoding="utf-8", newline="\n")
    print(txt)
    print(f"[OK] {REPORT_PATH} olusturuldu.")


if __name__ == "__main__":
    main()
