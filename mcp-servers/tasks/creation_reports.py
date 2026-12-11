"""Create owner-scoped reports from measured data, without a generation step."""
from dataclasses import dataclass
from html import escape

import creation_page as page
import creations


@dataclass
class Breakdown:
    label: str
    counts: list[tuple[str, int]]


@dataclass
class Report:
    title: str
    source: str
    total: int
    unit: str
    breakdowns: list[Breakdown]
    note: str = ""


_STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f6f8fb;color:#142639;font:16px/1.45 system-ui,sans-serif}
main{max-width:60rem;margin:auto;padding:clamp(16px,5vw,48px)}
h1,h2,p{margin:0 0 .55em;overflow-wrap:anywhere}
h1{font-size:clamp(25px,5vw,46px);line-height:1.12}
h2{font-size:1.25em}.source,.note{color:#40596a}
.total{font-size:2em;font-weight:700;color:#075c65}
.panel{background:white;border:1px solid #d6e1e6;padding:clamp(12px,3vw,28px);margin:1.5em 0}
table{width:100%;border-collapse:collapse;table-layout:fixed;font-variant-numeric:tabular-nums}
th,td{padding:.55em 0;border-bottom:1px solid #d8e3e9;text-align:left}
th[scope=row]{font-weight:500;width:64%;overflow-wrap:anywhere}
td,thead th:last-child{text-align:right}
.bar{display:block;height:.42em;background:#16818a;border-radius:2px;margin-top:.25em}
.slide{width:1280px;height:720px;background:white;padding:56px 64px;font-size:24px;overflow:hidden}
.slide h1{font-size:58px}.slide h2{font-size:40px}.slide .total{font-size:76px}
.slide td,.slide th{padding:5px 0}.slide th[scope=row]{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.slide .bar{height:5px;margin-top:3px}
"""


def _chart(label, counts, maximum):
    rows = []
    for category, count in counts:
        width = 100 * count / maximum if maximum else 0
        rows.append(f'<tr><th scope="row">{escape(category)}'
                    f'<span class="bar" aria-hidden="true" style="width:{width:.3f}%"></span>'
                    f'</th><td>{count:,}</td></tr>')
    return (f'<h2>{escape(label)}</h2><table aria-label="{escape(label)}">'
            '<thead><tr><th scope="col">Category</th><th scope="col">Count</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>')


def render_report(kind: str, report: Report) -> str:
    if kind not in (page.DATA, page.SLIDES):
        raise ValueError("Choose a dashboard or presentation.")
    title = escape(report.title)
    source = f'<p class="source">{escape(report.source)}</p>'
    total = f'<p class="total">{report.total:,} {escape(report.unit)}</p>'
    note = f'<p class="note">{escape(report.note)}</p>' if report.note else ""
    overview = f'<h1>{title}</h1>{source}{total}{note}'
    charts = []
    for group in report.breakdowns:
        maximum = max((count for _, count in group.counts), default=0)
        if kind == page.DATA:
            charts.append('<section class="panel">' + _chart(group.label, group.counts, maximum)
                          + '</section>')
        else:
            for start in range(0, len(group.counts), 7):
                heading = group.label if not start else group.label + " (continued)"
                chart = _chart(heading, group.counts[start:start + 7], maximum)
                charts.append(f'<section class="slide">{chart}</section>')
    if kind == page.SLIDES:
        if not charts:
            charts.append(f'<section class="slide"><h2>Records included</h2>{source}{total}</section>')
        body = f'<section class="slide">{overview}</section>' + "".join(charts)
    else:
        body = '<main>' + overview + "".join(charts) + '</main>'
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>'
            f'<style>{_STYLE}</style></head><body>{body}</body></html>')


async def save_report(email: str, kind: str, report: Report) -> dict:
    return await creations.start(email, kind, report.title, report.source[:creations.MAX_ASK],
                                 prepared_html=render_report(kind, report))


async def save_report_sheet(email: str, report: Report, rows: list[list[str]],
                            *, literal_columns: tuple[int, ...] = ()) -> dict:
    # The editor and Excel use an apostrophe to mark literal cell text. Titles
    # from connected records can themselves start with an equals sign or quote.
    cells = [[("'" + cell) if cell.startswith(("=", "'")) or
              (r > 0 and c in literal_columns and cell) else cell
              for c, cell in enumerate(row)] for r, row in enumerate(rows)]
    sheet = page._page_of(page.SHEET, report.title, page._in_script({"rows": cells}))
    return await creations.start(email, page.SHEET, report.title, report.source[:creations.MAX_ASK],
                                 prepared_html=sheet)
