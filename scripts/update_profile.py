#!/usr/bin/env python3
"""Keep the profile README live.

Runs hourly from GitHub Actions (.github/workflows/update-profile.yml):

1. Lists the owner's public, original repositories from the GitHub API and
   rewrites the "Latest on GitHub" table between the AUTO-PROJECTS markers
   in README.md (inserting the section on first run). A newly created or
   newly pushed repository therefore appears on the profile by itself.
2. Fetches the contribution calendar and redraws
   assets/contribution-graph.svg — an XY graph (X = week, Y = contributions
   that week) with a tall plot area, gridlines and highlighted peak/latest
   points, embedded in the Activity section.
3. Updates the public-project count in assets/github-activity.svg.

Only the marked auto section, the graph and that one count are touched;
everything else in the README is left exactly as written.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

USER = os.environ.get("GITHUB_REPOSITORY_OWNER", "ZEDx007-cyber")
TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN", "")
ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
GRAPH = ROOT / "assets" / "contribution-graph.svg"
ACTIVITY = ROOT / "assets" / "github-activity.svg"

START = "<!-- AUTO-PROJECTS:START -->"
END = "<!-- AUTO-PROJECTS:END -->"


def request(url: str, data: bytes | None = None) -> bytes:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{USER}-profile-updater",
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


# ---------------------------------------------------------------- projects
def fetch_repos() -> list[dict]:
    raw = request(
        f"https://api.github.com/users/{USER}/repos"
        "?per_page=100&type=owner&sort=pushed&direction=desc"
    )
    repos = json.loads(raw)
    projects = [
        r
        for r in repos
        if not r.get("private")
        and not r.get("fork")
        and r.get("name") != USER  # the profile repo itself
    ]
    projects.sort(key=lambda r: r.get("pushed_at") or "", reverse=True)
    return projects


def esc(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def render_projects(projects: list[dict], limit: int = 8) -> str:
    lines = [
        START,
        "",
        "| Project | What it is | Language | Last updated |",
        "|---|---|---|---|",
    ]
    for r in projects[:limit]:
        name = r["name"]
        url = r["html_url"]
        desc = esc(r.get("description") or "—")
        if r.get("archived"):
            desc += " *(archived)*"
        lang = r.get("language") or "—"
        pushed = (r.get("pushed_at") or "")[:10]
        try:
            when = datetime.strptime(pushed, "%Y-%m-%d").strftime("%d %b %Y")
        except ValueError:
            when = pushed or "—"
        stars = r.get("stargazers_count") or 0
        star = f" · ★ {stars}" if stars else ""
        lines.append(f"| [{name}]({url}){star} | {desc} | {lang} | {when} |")
    lines += [
        "",
        f"<sub>{len(projects)} public projects · this table updates itself "
        "every hour from the GitHub API</sub>",
        "",
        END,
    ]
    return "\n".join(lines)


# ------------------------------------------------------------- contributions
def fetch_contributions_graphql() -> list[tuple[date, int]]:
    query = """
    query($login: String!) {
      user(login: $login) {
        contributionsCollection {
          contributionCalendar {
            weeks { contributionDays { date contributionCount } }
          }
        }
      }
    }
    """
    payload = json.dumps({"query": query, "variables": {"login": USER}}).encode()
    data = json.loads(request("https://api.github.com/graphql", payload))
    weeks = (
        data["data"]["user"]["contributionsCollection"]["contributionCalendar"][
            "weeks"
        ]
    )
    days = []
    for week in weeks:
        for day in week["contributionDays"]:
            days.append(
                (
                    datetime.strptime(day["date"], "%Y-%m-%d").date(),
                    int(day["contributionCount"]),
                )
            )
    return sorted(days)


def fetch_contributions_html() -> list[tuple[date, int]]:
    """Fallback: parse the public contribution calendar fragment."""
    html = request(f"https://github.com/users/{USER}/contributions").decode(
        "utf-8", "replace"
    )
    days: dict[date, int] = {}
    # Tooltips read like "5 contributions on December 27, 2026" /
    # "No contributions on Dec 27, 2026" (ordinal suffixes handled too).
    pattern = re.compile(
        r"(No|\d+)\s+contributions?\s+on\s+"
        r"([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?,\s+(\d{4})"
    )
    for count, month, day, year in pattern.findall(html):
        for fmt in ("%B %d %Y", "%b %d %Y"):
            try:
                when = datetime.strptime(f"{month} {day} {year}", fmt).date()
                break
            except ValueError:
                continue
        else:
            continue
        days[when] = 0 if count == "No" else int(count)
    if not days:
        raise RuntimeError("no contribution days parsed from calendar HTML")
    return sorted(days.items())


def fetch_contributions() -> list[tuple[date, int]]:
    try:
        return fetch_contributions_graphql()
    except Exception as exc:  # token scope / API change: try the public page
        print(f"GraphQL contributions failed ({exc}); trying HTML", file=sys.stderr)
        return fetch_contributions_html()


def weekly(days: list[tuple[date, int]], weeks: int = 26):
    """Aggregate daily counts into Monday-start weeks, last `weeks` of them."""
    if not days:
        return []
    by_week: dict[date, int] = {}
    for when, count in days:
        monday = when - timedelta(days=when.weekday())
        by_week[monday] = by_week.get(monday, 0) + count
    last_monday = max(by_week)
    series = []
    for i in range(weeks - 1, -1, -1):
        monday = last_monday - timedelta(weeks=i)
        series.append((monday, by_week.get(monday, 0)))
    return series


def render_graph(days: list[tuple[date, int]]) -> str:
    series = weekly(days, 26)
    total = sum(c for _, c in days)
    width, height = 820, 340
    left, right, top, bottom = 56, 24, 64, 46
    plot_w = width - left - right
    plot_h = height - top - bottom
    peak = max((c for _, c in series), default=0)
    y_max = max(5, ((peak + 4) // 5) * 5)  # round up to a multiple of 5
    step = 5 if y_max <= 25 else 10

    def x(i: int) -> float:
        return left + plot_w * i / max(1, len(series) - 1)

    def y(v: float) -> float:
        return top + plot_h * (1 - v / y_max)

    points = [(x(i), y(c)) for i, (_, c) in enumerate(series)]
    line = " ".join(f"{px:.1f},{py:.1f}" for px, py in points)
    area = (
        f"M{points[0][0]:.1f},{y(0):.1f} "
        + " ".join(f"L{px:.1f},{py:.1f}" for px, py in points)
        + f" L{points[-1][0]:.1f},{y(0):.1f} Z"
    )

    grid, labels = [], []
    v = 0
    while v <= y_max:
        gy = y(v)
        grid.append(
            f'<line class="grid" x1="{left}" y1="{gy:.1f}" '
            f'x2="{width - right}" y2="{gy:.1f}"/>'
        )
        labels.append(
            f'<text class="tick right" x="{left - 8}" y="{gy + 4:.1f}">{v}</text>'
        )
        v += step
    # X labels: first week of each month in the window.
    seen_months = set()
    for i, (monday, _) in enumerate(series):
        key = (monday.year, monday.month)
        if key not in seen_months:
            seen_months.add(key)
            labels.append(
                f'<text class="tick mid" x="{x(i):.1f}" y="{height - 24}">'
                f"{monday.strftime('%b')}</text>"
            )

    peak_i = max(range(len(series)), key=lambda i: series[i][1])
    last_i = len(series) - 1
    highlights = []
    for i, cls, note in (
        (peak_i, "peak", f"best week: {series[peak_i][1]}"),
        (last_i, "last", f"this week: {series[last_i][1]}"),
    ):
        px, py = points[i]
        anchor = "end" if i == last_i else "middle"
        tx = px - 6 if i == last_i else px
        highlights.append(
            f'<circle class="dot {cls}" cx="{px:.1f}" cy="{py:.1f}" r="5"/>'
            f'<text class="note" text-anchor="{anchor}" x="{tx:.1f}" '
            f'y="{max(18, py - 12):.1f}">{note}</text>'
        )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Contribution activity graph for {USER}: {total} contributions in the last year, weekly">
<style>
:root{{--bg:#ffffff;--border:#d0d7de;--text:#1f2328;--muted:#656d76;--grid:#eaeef2;--line:#0a7d5c;--fill:rgba(10,125,92,.16);--peak:#0969da}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0d1117;--border:#30363d;--text:#e6edf3;--muted:#8b949e;--grid:#21262d;--line:#2ee6a8;--fill:rgba(46,230,168,.16);--peak:#58a6ff}}}}
text{{font-family:-apple-system,'Segoe UI',Helvetica,Arial,sans-serif}}
.card{{fill:var(--bg);stroke:var(--border)}}
.head{{font-size:15px;font-weight:600;fill:var(--text)}}
.sub{{font-size:12px;fill:var(--muted)}}
.tick{{font-size:11.5px;fill:var(--muted)}} .right{{text-anchor:end}} .mid{{text-anchor:middle}}
.axis{{font-size:12px;font-weight:600;fill:var(--muted)}}
.grid{{stroke:var(--grid);stroke-width:1}}
.axisline{{stroke:var(--border);stroke-width:1.5}}
.area{{fill:var(--fill)}}
.line{{fill:none;stroke:var(--line);stroke-width:3;stroke-linejoin:round;stroke-linecap:round}}
.dot{{stroke:var(--bg);stroke-width:2}} .dot.peak{{fill:var(--peak)}} .dot.last{{fill:var(--line)}}
.note{{font-size:12px;font-weight:600;fill:var(--text)}}
</style>
<rect class="card" x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="8"/>
<text class="head" x="24" y="32">Contribution activity</text>
<text class="sub" x="24" y="52">{total} contributions in the last year · weekly totals, last 26 weeks</text>
{''.join(grid)}
<line class="axisline" x1="{left}" y1="{top}" x2="{left}" y2="{y(0):.1f}"/>
<line class="axisline" x1="{left}" y1="{y(0):.1f}" x2="{width - right}" y2="{y(0):.1f}"/>
<path class="area" d="{area}"/>
<polyline class="line" points="{line}"/>
{''.join(highlights)}
{''.join(labels)}
<text class="axis" x="{left + plot_w / 2:.0f}" y="{height - 6}" text-anchor="middle">Week</text>
<text class="axis" transform="rotate(-90 16 {top + plot_h / 2:.0f})" x="16" y="{top + plot_h / 2:.0f}" text-anchor="middle">Contributions</text>
</svg>
"""


# ------------------------------------------------------------------- README
def update_readme(text: str, projects_md: str) -> str:
    if START in text and END in text:
        text = re.sub(
            re.escape(START) + r".*?" + re.escape(END),
            lambda _: projects_md,
            text,
            flags=re.S,
        )
    else:
        section = (
            "\n### Latest on GitHub\n\n"
            + projects_md
            + "\n\n<br/>\n"
        )
        if "\n### Toolkit" in text:
            text = text.replace("\n### Toolkit", section + "\n### Toolkit", 1)
        else:
            text = text.rstrip() + "\n" + section

    if "contribution-graph.svg" not in text:
        graph_md = (
            '\n<p align="center">\n'
            '  <img src="assets/contribution-graph.svg" '
            'alt="Contribution activity XY graph: contributions per week, '
            'last 26 weeks" width="100%"/>\n'
            "</p>\n"
        )
        anchor = 'alt="GitHub activity summary" width="100%"/>\n</p>\n'
        if anchor in text:
            text = text.replace(anchor, anchor + graph_md, 1)
        elif "\n### Activity" in text:
            text = text.replace("\n### Activity", "\n### Activity\n" + graph_md, 1)

    text = text.replace(
        "activity, 3D calendar and snake are regenerated by GitHub Actions",
        "latest projects, XY contribution graph, 3D calendar and snake "
        "are regenerated by GitHub Actions",
    )
    return text


def update_activity_count(count: int) -> None:
    if not ACTIVITY.exists():
        return
    svg = ACTIVITY.read_text()
    new = re.sub(
        r'(<text class="num" x="24" y="80">)\d+(</text>'
        r'<text class="muted" x="24" y="100">Public projects</text>)',
        rf"\g<1>{count}\g<2>",
        svg,
    )
    if new != svg:
        ACTIVITY.write_text(new)


def main() -> int:
    projects = fetch_repos()
    print(f"{len(projects)} public original projects")
    for r in projects:
        print(" -", r["name"], r.get("pushed_at"))

    readme = README.read_text()
    updated = update_readme(readme, render_projects(projects))
    if updated != readme:
        README.write_text(updated)
        print("README updated")

    update_activity_count(len(projects))

    try:
        days = fetch_contributions()
    except Exception as exc:
        # Keep the previous graph rather than failing the whole update.
        print(f"contributions unavailable, keeping old graph: {exc}", file=sys.stderr)
        return 0
    print(f"{sum(c for _, c in days)} contributions over {len(days)} days")
    GRAPH.parent.mkdir(parents=True, exist_ok=True)
    svg = render_graph(days)
    if not GRAPH.exists() or GRAPH.read_text() != svg:
        GRAPH.write_text(svg)
        print("contribution graph updated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
