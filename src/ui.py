"""
Rich Terminal UI & Report Generation
======================================
Beautiful terminal output for the World Cup betting analysis system.

Features:
  - Color-coded confidence indicators
  - Formatted tables with alignment
  - Progress bars for simulations
  - Live-updating displays
  - HTML & Markdown report export
  - Graceful fallback when Rich is not installed

Dependencies (optional but recommended):
  pip install rich
"""

import sys
import os
import time
from datetime import datetime
from typing import List, Dict, Optional, Callable, Any

# Try to import Rich; fall back gracefully
try:
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.progress import (
        Progress, SpinnerColumn, TextColumn, BarColumn,
        TimeElapsedColumn, TimeRemainingColumn, TaskProgressColumn,
    )
    from rich.live import Live
    from rich.box import ROUNDED, SIMPLE
    HAS_RICH = True
except ImportError:
    HAS_RICH = False


# ---------------------------------------------------------------------------
# Color constants
# ---------------------------------------------------------------------------

COLORS = {
    'green': '\033[92m',
    'yellow': '\033[93m',
    'red': '\033[91m',
    'blue': '\033[94m',
    'cyan': '\033[96m',
    'magenta': '\033[95m',
    'white': '\033[97m',
    'bold': '\033[1m',
    'dim': '\033[2m',
    'reset': '\033[0m',
}

CONFIDENCE_EMOJI = {'high': '🟢', 'medium': '🟡', 'low': '🟠'}
DRAWDOWN_EMOJI = {'normal': '🟢', 'cautious': '🟡', 'emergency': '🔴'}


# ---------------------------------------------------------------------------
# Rich-based UI
# ---------------------------------------------------------------------------

class TerminalUI:
    """Terminal UI with Rich support, graceful plain-text fallback."""

    def __init__(self):
        # Rich's legacy Windows renderer can fail when stdout is piped through
        # PowerShell cmdlets (for example `| Select-Object -First 20`).  Use
        # plain text automatically outside an interactive TTY so CLI commands
        # remain scriptable and CI-friendly.
        self.use_rich = bool(HAS_RICH and getattr(sys.stdout, 'isatty', lambda: False)())
        self.console = Console() if self.use_rich else None

    # ------------------------------------------------------------------
    # Headers & Sections
    # ------------------------------------------------------------------

    def header(self, title: str, subtitle: str = ''):
        """Display a styled header."""
        if self.use_rich:
            lines = [f"[bold cyan]{title}[/bold cyan]"]
            if subtitle:
                lines.append(f"[dim]{subtitle}[/dim]")
            self.console.print(Panel(
                '\n'.join(lines),
                box=ROUNDED,
                border_style='cyan',
            ))
        else:
            print(f"\n{COLORS['bold']}{COLORS['cyan']}{'='*65}{COLORS['reset']}")
            print(f"  {title}")
            if subtitle:
                print(f"  {COLORS['dim']}{subtitle}{COLORS['reset']}")
            print(f"{COLORS['bold']}{COLORS['cyan']}{'='*65}{COLORS['reset']}")

    def section(self, title: str):
        """Display a section header."""
        if self.use_rich:
            self.console.print(f"\n[bold yellow]▸ {title}[/bold yellow]")
        else:
            print(f"\n{COLORS['yellow']}{COLORS['bold']}▸ {title}{COLORS['reset']}")

    # ------------------------------------------------------------------
    # Tables
    # ------------------------------------------------------------------

    def table(self, headers: List[str], rows: List[List[Any]],
              title: str = '', highlight_col: int = -1,
              col_styles: List[str] = None):
        """Display a formatted table."""
        if self.use_rich:
            tbl = Table(
                title=title,
                box=ROUNDED,
                header_style='bold cyan',
                border_style='grey50',
                row_styles=['', 'dim'],
            )
            for i, h in enumerate(headers):
                style = col_styles[i] if col_styles and i < len(col_styles) else None
                tbl.add_column(h, style=style, justify='right' if i > 0 else 'left')

            for row in rows:
                formatted = []
                for j, cell in enumerate(row):
                    if j == highlight_col:
                        color = self._edge_color(cell) if isinstance(cell, (int, float)) else None
                        formatted.append(self._color_str(str(cell), color))
                    else:
                        formatted.append(str(cell))
                tbl.add_row(*formatted)

            self.console.print(tbl)
        else:
            # Plain-text table
            col_widths = [len(h) for h in headers]
            for row in rows:
                for j, cell in enumerate(row):
                    col_widths[j] = max(col_widths[j], len(str(cell)))

            sep = '+' + '+'.join('-' * (w + 2) for w in col_widths) + '+'
            header_line = '|' + '|'.join(
                f' {h:<{col_widths[i]}} ' for i, h in enumerate(headers)) + '|'

            if title:
                print(f"\n{title}")

            print(sep)
            print(header_line)
            print(sep)

            for row in rows:
                line = '|'
                for j, cell in enumerate(row):
                    line += f' {str(cell):<{col_widths[j]}} '
                line += '|'
                print(line)

            print(sep)

    def match_prediction_table(self, predictions: List[Dict]):
        """Display match predictions in a nice table."""
        headers = ['Match', '1X2 Model', 'Best Bet', 'Edge', 'Conf', 'Stake']
        rows = []

        for p in predictions:
            model = p.get('model', p)
            model_str = f"{model.get('home', p.get('prob_home', 0)):.0%}/{model.get('draw', p.get('prob_draw', 0)):.0%}/{model.get('away', p.get('prob_away', 0)):.0%}"
            edge = p.get('edge', 0)
            conf = p.get('confidence', 'low')
            stake = p.get('recommended_stake', 0)

            rows.append([
                p.get('match', '?'),
                model_str,
                p.get('best_bet', '-'),
                f"{edge:+.1%}",
                f"{CONFIDENCE_EMOJI.get(conf, '')} {conf}",
                f"¥{stake:.0f}",
            ])

        self.table(headers, rows, title='Match Predictions', highlight_col=3)

    # ------------------------------------------------------------------
    # Value Bet Display
    # ------------------------------------------------------------------

    def value_bets(self, bets: List[Any], bankroll: float = 0):
        """Display value bets with rich formatting."""
        if not bets:
            self._plain(f"\n  {'⚠️' if self.use_rich else '⚠️'}  No value bets found. Discipline preserves capital.")
            return

        self.section(f"Value Bets ({len(bets)} found)")

        headers = ['#', 'Match', 'Selection', 'Odds', 'Edge', 'Conf', 'Stake']
        rows = []

        for i, b in enumerate(bets, 1):
            match = b.match if hasattr(b, 'match') else b.get('match', '')
            bet_type = b.bet_type if hasattr(b, 'bet_type') else b.get('bet_type', '')
            odds = b.odds if hasattr(b, 'odds') else b.get('odds', 0)
            edge = b.edge if hasattr(b, 'edge') else b.get('edge', 0)
            conf = b.confidence if hasattr(b, 'confidence') else b.get('confidence', 'low')
            stake = b.recommended_stake if hasattr(b, 'recommended_stake') else b.get('recommended_stake', 0)

            # Label
            label = bet_type.upper()
            if bet_type == 'home':
                label = match.split(' vs ')[0] + ' WIN'
            elif bet_type == 'away':
                label = match.split(' vs ')[1] + ' WIN' if ' vs ' in match else bet_type
            elif bet_type == 'draw':
                label = 'DRAW'

            rows.append([str(i), match, label, f"{odds:.2f}",
                        f"{edge:+.1%}", f"{CONFIDENCE_EMOJI.get(conf, '')} {conf}",
                        f"¥{stake:.0f}"])

        self.table(headers, rows, title='', highlight_col=4)

    # ------------------------------------------------------------------
    # Bankroll Dashboard
    # ------------------------------------------------------------------

    def bankroll_dashboard(self, stats):
        """Display a bankroll status dashboard."""
        if self.use_rich:
            panel_items = [
                f"[bold]💰 Capital:[/bold] [green]¥{stats.current_capital:,.0f}[/green]",
                f"[bold]📈 Growth:[/bold] {'[green]' if stats.growth >= 0 else '[red]'}{stats.growth:+.1%}[/]",
                f"[bold]📊 Bets:[/bold] {stats.total_bets} settled / {getattr(stats, 'pending', 0)} pending ({stats.win_rate:.0%} WR)",
                f"[bold]💵 P&L:[/bold] {'[green]' if stats.total_profit >= 0 else '[red]'}¥{stats.total_profit:+,.0f}[/]",
                f"[bold]🎯 Pending Exp:[/bold] ¥{getattr(stats, 'pending_stake', 0):,.0f}",
                f"[bold]📉 Max DD:[/bold] [red]{stats.max_drawdown:.1%}[/red]",
            ]
            if hasattr(stats, 'sharpe_ratio'):
                panel_items.append(f"[bold]📐 Sharpe:[/bold] {stats.sharpe_ratio:.2f}")

            self.console.print(Panel(
                '  |  '.join(panel_items),
                title='[bold]Bankroll Status[/bold]',
                border_style='green' if stats.growth >= 0 else 'red',
                box=ROUNDED,
            ))
        else:
            print(f"\n💰 Capital: ¥{stats.current_capital:,.0f} | Growth: {stats.growth:+.1%}")
            print(f"📊 Bets: {stats.total_bets} settled / {getattr(stats, 'pending', 0)} pending | "
                  f"Win Rate: {stats.win_rate:.0%} | P&L: ¥{stats.total_profit:+,.0f} | "
                  f"Pending Exposure: ¥{getattr(stats, 'pending_stake', 0):,.0f}")

    # ------------------------------------------------------------------
    # Simulation Progress
    # ------------------------------------------------------------------

    def simulation_progress(self, n_total: int) -> Callable:
        """Create a progress callback for simulation."""
        if self.use_rich:
            progress = Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TaskProgressColumn(),
                TextColumn("•"),
                TimeElapsedColumn(),
                TextColumn("•"),
                TimeRemainingColumn(),
            )
            task = progress.add_task("[cyan]Simulating...", total=n_total)
            progress.start()

            def update(i: int, total: int):
                progress.update(task, completed=i)

            # Return a cleanup function
            class ProgressWrapper:
                def __init__(self, prog, updater):
                    self.prog = prog
                    self.update = updater
                def stop(self):
                    self.prog.stop()

            return ProgressWrapper(progress, update)
        else:
            class PlainProgress:
                def __init__(self, total):
                    self.total = total
                    self.start = time.time()
                def update(self, i, total):
                    elapsed = time.time() - self.start
                    rate = i / elapsed if elapsed > 0 else 0
                    eta = (total - i) / rate if rate > 0 else 0
                    print(f"  Progress: {i:,}/{total:,} ({i/total:.0%}) | "
                          f"{rate:.0f} sim/s | ETA: {eta:.0f}s", end='\r')
                def stop(self):
                    print()  # newline

            return PlainProgress(n_total)

    # ------------------------------------------------------------------
    # Championship probabilities table
    # ------------------------------------------------------------------

    def championship_table(self, champ_probs: Dict[str, float],
                           final_probs: Dict[str, float] = None,
                           semi_probs: Dict[str, float] = None,
                           top_n: int = 20, title: str = 'Championship Probabilities'):
        """Display championship probability rankings."""
        sorted_teams = sorted(champ_probs.items(), key=lambda x: x[1], reverse=True)[:top_n]

        headers = ['Rank', 'Team', '🏆 Win', 'Final', 'Semi', 'Fair Odds']
        rows = []

        for rank, (team, prob) in enumerate(sorted_teams, 1):
            fair_odds = 1.0 / prob if prob > 0 else 9999
            final_p = (final_probs or {}).get(team, 0)
            semi_p = (semi_probs or {}).get(team, 0)

            # Color-code top 3
            if rank == 1:
                team_display = f"🥇 {team}"
            elif rank == 2:
                team_display = f"🥈 {team}"
            elif rank == 3:
                team_display = f"🥉 {team}"
            else:
                team_display = team

            rows.append([
                str(rank), team_display,
                f"{prob:.1%}", f"{final_p:.1%}",
                f"{semi_p:.1%}", f"{fair_odds:.1f}",
            ])

        self.table(headers, rows, title=title)

    # ------------------------------------------------------------------
    # Backtest Report
    # ------------------------------------------------------------------

    def backtest_report(self, result):
        """Display backtest results."""
        self.header('Backtest Results', f'Strategy: {result.strategy_name}')

        # KPIs
        if self.use_rich:
            kpi_table = Table(box=SIMPLE, show_header=False)
            kpi_table.add_column('Metric', style='bold')
            kpi_table.add_column('Value', justify='right')

            kpi_table.add_row('Final Capital', f"¥{result.final_capital:,.0f}")
            kpi_table.add_row('Total Return',
                            f"[green]{result.total_return:+.1%}[/green]" if result.total_return >= 0
                            else f"[red]{result.total_return:+.1%}[/red]")
            kpi_table.add_row('Total Bets', str(result.total_bets))
            kpi_table.add_row('Win Rate', f"{result.win_rate:.1%}")
            kpi_table.add_row('ROI', f"{result.roi:+.1%}")
            kpi_table.add_row('Sharpe Ratio', f"{result.sharpe_ratio:.3f}")
            kpi_table.add_row('Max Drawdown', f"[red]{result.max_drawdown:.1%}[/red]")
            kpi_table.add_row('Profit Factor', f"{result.profit_factor:.2f}")

            self.console.print(Panel(kpi_table, title='[bold]Performance Summary[/bold]',
                                     border_style='cyan', box=ROUNDED))
        else:
            print(f"\n  Final: ¥{result.final_capital:,.0f} ({result.total_return:+.1%})")
            print(f"  Bets: {result.total_bets} | WR: {result.win_rate:.1%} | ROI: {result.roi:+.1%}")
            print(f"  Sharpe: {result.sharpe_ratio:.3f} | Max DD: {result.max_drawdown:.1%}")

        # By confidence
        self.section('By Confidence Tier')
        conf_headers = ['Confidence', 'Hit Rate', 'ROI']
        conf_rows = []
        for conf in ('high', 'medium', 'low'):
            hr = result.hit_rate_by_confidence.get(conf, 0)
            roi = result.roi_by_confidence.get(conf, 0)
            conf_rows.append([f"{CONFIDENCE_EMOJI.get(conf, '')} {conf}", f"{hr:.1%}", f"{roi:+.1%}"])
        self.table(conf_headers, conf_rows)

    # ------------------------------------------------------------------
    # Live display
    # ------------------------------------------------------------------

    def live_display(self, render_fn: Callable[[], Any], refresh_per_second: float = 4):
        """Create a live-updating display."""
        if self.use_rich:
            return Live(render_fn(), refresh_per_second=refresh_per_second, console=self.console)
        else:
            # No live display in plain mode — just call once
            render_fn()
            return None

    # ------------------------------------------------------------------
    # Utilities
    # ------------------------------------------------------------------

    def success(self, msg: str):
        if self.use_rich:
            self.console.print(f'[green]✅ {msg}[/green]')
        else:
            print(f'✅ {msg}')

    def warning(self, msg: str):
        if self.use_rich:
            self.console.print(f'[yellow]⚠️  {msg}[/yellow]')
        else:
            print(f'⚠️  {msg}')

    def error(self, msg: str):
        if self.use_rich:
            self.console.print(f'[red]❌ {msg}[/red]')
        else:
            print(f'❌ {msg}')

    def info(self, msg: str):
        if self.use_rich:
            self.console.print(f'[blue]ℹ️  {msg}[/blue]')
        else:
            print(f'ℹ️  {msg}')

    def _edge_color(self, edge: float) -> Optional[str]:
        if edge >= 0.10:
            return 'green'
        elif edge >= 0.05:
            return 'yellow'
        elif edge >= 0.02:
            return 'default'
        return 'red'

    def _color_str(self, text: str, color: Optional[str]) -> str:
        if not self.use_rich or not color:
            return text
        return f'[{color}]{text}[/{color}]'

    def _plain(self, text: str):
        """Print without Rich formatting."""
        if self.use_rich:
            self.console.print(text)
        else:
            print(text)


# ---------------------------------------------------------------------------
# Report Export
# ---------------------------------------------------------------------------

def export_html_report(data: Dict, output_path: str):
    """Export analysis results as an HTML report."""
    picks = data.get('picks', [])
    pending = data.get('pending_bets', [])
    bankroll_stats = data.get('bankroll_stats', {})
    generated_at = data.get('generated_at') or datetime.now().isoformat(timespec='seconds')

    def _pick_rows(items):
        rows = []
        for pick in items:
            match = getattr(pick, 'match', pick.get('match', '?'))
            bet_type = getattr(pick, 'bet_type', pick.get('bet_type', '?'))
            market = getattr(pick, 'market', pick.get('market', '1X2'))
            odds = getattr(pick, 'odds', pick.get('odds', 0))
            edge = getattr(pick, 'edge', pick.get('edge', 0))
            confidence = getattr(pick, 'confidence', pick.get('confidence', 'low'))
            stake = getattr(pick, 'recommended_stake', pick.get('recommended_stake', 0))
            rows.append(
                f"<tr><td>{match}</td><td>{bet_type}</td><td>{market}</td>"
                f"<td>{odds:.2f}</td><td>{edge:+.1%}</td><td>{confidence}</td><td>¥{stake:.0f}</td></tr>"
            )
        return "\n".join(rows) or "<tr><td colspan='7'>No picks</td></tr>"

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <title>World Cup 2026 Betting Report</title>
    <style>
        body {{ font-family: -apple-system, system-ui, sans-serif; max-width: 900px; margin: auto; padding: 20px; background: #0d1117; color: #c9d1d9; }}
        h1 {{ color: #58a6ff; border-bottom: 2px solid #30363d; padding-bottom: 10px; }}
        h2 {{ color: #f0883e; }}
        table {{ width: 100%; border-collapse: collapse; margin: 15px 0; }}
        th {{ background: #21262d; color: #58a6ff; padding: 10px; text-align: left; border: 1px solid #30363d; }}
        td {{ padding: 8px 10px; border: 1px solid #30363d; }}
        tr:nth-child(even) {{ background: #161b22; }}
        .positive {{ color: #3fb950; }}
        .negative {{ color: #f85149; }}
        .high {{ color: #3fb950; font-weight: bold; }}
        .medium {{ color: #d29922; }}
        .low {{ color: #f0883e; }}
        .kpi {{ display: inline-block; margin: 10px 20px 10px 0; padding: 15px; background: #21262d; border-radius: 8px; min-width: 120px; text-align: center; }}
        .kpi .value {{ font-size: 1.5em; font-weight: bold; }}
        .kpi .label {{ font-size: 0.8em; color: #8b949e; }}
    </style>
</head>
<body>
    <h1>World Cup 2026 Betting Analysis Report</h1>
    <p>Generated At: {generated_at}</p>
    <p>Analysis Date: {data.get('date', 'N/A')}</p>
    <div class="kpi"><div class="value">¥{data.get('bankroll', 0):,.0f}</div><div class="label">Bankroll</div></div>
    <div class="kpi"><div class="value">¥{data.get('total_stake', 0):,.0f}</div><div class="label">Planned Stake</div></div>
    <div class="kpi"><div class="value">¥{bankroll_stats.get('pending_stake', 0):,.0f}</div><div class="label">Pending Exposure</div></div>
    <div class="kpi"><div class="value">{bankroll_stats.get('pending', len(pending))}</div><div class="label">Pending Bets</div></div>

    <h2>Value Picks</h2>
    <table>
      <thead><tr><th>Match</th><th>Selection</th><th>Market</th><th>Odds</th><th>Edge</th><th>Confidence</th><th>Stake</th></tr></thead>
      <tbody>{_pick_rows(picks)}</tbody>
    </table>

    <h2>Pending Bets</h2>
    <table>
      <thead><tr><th>Date</th><th>Match</th><th>Type</th><th>Odds</th><th>Stake</th><th>Status</th></tr></thead>
      <tbody>
        {"".join(
            f"<tr><td>{bet.date}</td><td>{bet.match}</td><td>{bet.bet_type}</td><td>{bet.odds:.2f}</td><td>¥{bet.stake:.0f}</td><td>{bet.result or 'pending'}</td></tr>"
            for bet in pending
        ) or "<tr><td colspan='6'>No pending bets</td></tr>"}
      </tbody>
    </table>

    <h2>Metadata</h2>
    <ul>
      <li>Source: {data.get('source', 'daily_picks')}</li>
      <li>Risk Profile: {data.get('risk_profile', 'unknown')}</li>
      <li>Strategy Version: {data.get('strategy_version', 'v5')}</li>
    </ul>
</body>
</html>"""

    os.makedirs(os.path.dirname(output_path) or '.', exist_ok=True)
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(html)
    print(f"Report exported to {output_path}")


def export_markdown_report(data: Dict, output_path: str):
    """Export analysis as a Markdown report."""
    pending = data.get('pending_bets', [])
    bankroll_stats = data.get('bankroll_stats', {})
    lines = [
        "# World Cup 2026 Betting Report",
        f"**Date:** {data.get('date', 'N/A')}",
        f"**Generated At:** {data.get('generated_at') or datetime.now().isoformat(timespec='seconds')}",
        f"**Bankroll:** ¥{data.get('bankroll', 0):,.0f}",
        f"**Planned Stake:** ¥{data.get('total_stake', 0):,.0f}",
        f"**Pending Exposure:** ¥{bankroll_stats.get('pending_stake', 0):,.0f}",
        f"**Risk Profile:** {data.get('risk_profile', 'unknown')}",
        "",
        "## Value Bets",
        "",
    ]

    for pick in data.get('picks', []):
        match = pick.get('match', pick.match if hasattr(pick, 'match') else '?')
        bet_type = pick.get('bet_type', pick.bet_type if hasattr(pick, 'bet_type') else '?')
        odds = pick.get('odds', pick.odds if hasattr(pick, 'odds') else 0)
        edge = pick.get('edge', pick.edge if hasattr(pick, 'edge') else 0)
        stake = pick.get('recommended_stake', pick.recommended_stake if hasattr(pick, 'recommended_stake') else 0)

        lines += [
            f"### {match} → {bet_type}",
            f"- **Odds:** {odds:.2f}",
            f"- **Edge:** {edge:+.1%}",
            f"- **Stake:** ¥{stake:.0f}",
            "",
        ]

    lines += [
        "## Pending Bets",
        "",
        "| Date | Match | Type | Odds | Stake | Status |",
        "|---|---|---:|---:|---:|---|",
    ]
    if pending:
        for bet in pending:
            lines.append(
                f"| {bet.date} | {bet.match} | {bet.bet_type} | {bet.odds:.2f} | ¥{bet.stake:.0f} | {bet.result or 'pending'} |"
            )
    else:
        lines.append("| - | No pending bets | - | - | - | - |")

    lines += [
        "",
        "## Metadata",
        "",
        f"- Source: {data.get('source', 'daily_picks')}",
        f"- Strategy Version: {data.get('strategy_version', 'v5')}",
    ]

    os.makedirs(os.path.dirname(output_path) or '.', exist_ok=True)
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    print(f"Markdown report exported to {output_path}")


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

def main():
    ui = TerminalUI()

    ui.header('World Cup 2026 Betting Analysis System', 'v3.0 — Poisson Model + Adaptive Kelly')

    # Demo tables
    ui.section('Sample Value Bets')
    demo_bets = [
        type('VB', (), {
            'match': 'Brazil vs Morocco',
            'bet_type': 'home',
            'odds': 1.53,
            'edge': 0.12,
            'confidence': 'high',
            'recommended_stake': 120,
        })(),
        type('VB', (), {
            'match': 'England vs Croatia',
            'bet_type': 'draw',
            'odds': 3.40,
            'edge': 0.07,
            'confidence': 'medium',
            'recommended_stake': 45,
        })(),
    ]
    ui.value_bets(demo_bets)

    # Demo championship table
    ui.section('Championship (Demo Data)')
    demo_champs = {
        'Brazil': 0.18, 'France': 0.16, 'Argentina': 0.14,
        'Spain': 0.12, 'England': 0.10, 'Germany': 0.08,
        'Portugal': 0.06, 'Netherlands': 0.05,
    }
    demo_finals = {
        'Brazil': 0.30, 'France': 0.26, 'Argentina': 0.22,
        'Spain': 0.18, 'England': 0.16, 'Germany': 0.14,
        'Portugal': 0.10, 'Netherlands': 0.08,
    }
    ui.championship_table(demo_champs, demo_finals, top_n=8)

    ui.success('UI module loaded successfully!')
    if not HAS_RICH:
        ui.warning('Install "rich" for colorful output: pip install rich')


if __name__ == '__main__':
    main()
