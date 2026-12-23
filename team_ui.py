"""The look of the team dashboard (2026-12-22): cued.fit's own system, not the admin console's.

The site's tokens are copied here by value (the two repos share no build): the creams, the one
brand blue #006EFD, warm hairlines, white cards with no shadows, Hedvig Letters Serif for the
page headline and Outfit for everything else, the blue circle-and-dot mark with the blue
wordmark, lowercase headlines that end in a period. Both fonts are the files the invite card
already ships in assets/fonts, served from the dashboard's own /font/ so the page calls no outside host.

  page()        the signed-in shell: brand, the three pages, the range chips, who is signed in
  auth_page()   the sign-in and set-your-password screens (mascot with the lock on cream)
  stat() hero() delta()     the number tiles
  line_chart() column_chart() bar_list() funnel() segmented()     the charts
  table()       plain tables; every chart also carries its own "show as table"

Charts are HTML with a stretched SVG behind them, so text stays its real size at any width.
The numbers a chart draws are also in its table, and CHART_JS adds a hover / arrow-key readout
that is built with textContent. Series colours (blue, orange, aqua) were checked together for
colour-blind separation on the white card; text never wears a series colour.

Everything a caller passes in is escaped here; nothing in this module trusts a label.
"""
from __future__ import annotations

import json
import math
from datetime import datetime

from markupsafe import Markup, escape

import config

BASE = config.TEAM_DASHBOARD_PATH

RANGE_LABELS = {7: "7 days", 30: "30 days", 84: "12 weeks"}
NAV = (("overview", "Overview", BASE), ("product", "Product", BASE + "/product"), ("website", "Website", BASE + "/website"))
SERIES = {"s1": "#006EFD", "s2": "#E9902E", "s3": "#00B894", "quiet": "#CFC5BA"}

CSS = """
@font-face{font-family:'Outfit';src:url('__BASE__/font/outfit.ttf') format('truetype');font-weight:100 900;font-display:swap}
@font-face{font-family:'Hedvig Letters Serif';src:url('__BASE__/font/hedvig.ttf') format('truetype');font-weight:400;font-display:swap}
:root{color-scheme:light;
  --blue:#006EFD;--blue-hover:#0052BD;--blue-soft:#E9F1FF;--blue-text:#0063E3;
  --ink:#0B0B0C;--ink-2:#5A5A60;--ink-3:#6A6A70;
  --cream:#F5EAE0;--cream-2:#FBF6F1;--line:#E8DCCF;--fill:#EFE3D7;--card:#FFFFFF;
  --grid:#F2ECE5;--axis:#D9CDC0;
  --s1:#006EFD;--s2:#E9902E;--s3:#00B894;--quiet:#CFC5BA;
  --up:#0B7A3B;--down:#C03030;
  --f-head:'Hedvig Letters Serif',Georgia,'Times New Roman',serif;
  --f-ui:'Outfit',-apple-system,BlinkMacSystemFont,'Segoe UI',system-ui,sans-serif;
  --pad:28px}
*{box-sizing:border-box;margin:0;padding:0}
html{-webkit-text-size-adjust:100%}
body{font-family:var(--f-ui);font-weight:400;font-size:15px;line-height:1.45;background:var(--cream-2);color:var(--ink);-webkit-font-smoothing:antialiased;min-height:100vh}
a{color:var(--blue-text);text-decoration:none}a:hover{text-decoration:underline}
button,input{font:inherit;color:inherit}
:focus-visible{outline:2px solid var(--blue);outline-offset:3px;border-radius:6px}
.sr{position:absolute;width:1px;height:1px;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap}
.wrap{max-width:1180px;margin:0 auto;padding:0 var(--pad)}

/* top bar */
.top{position:sticky;top:0;z-index:30;background:color-mix(in srgb,var(--cream-2) 82%,transparent);-webkit-backdrop-filter:blur(14px) saturate(1.2);backdrop-filter:blur(14px) saturate(1.2);border-bottom:1px solid var(--line)}
.top .wrap{display:flex;align-items:center;gap:28px;height:68px}
.brand{display:flex;align-items:center;gap:9px;font-size:22px;letter-spacing:-.2px;color:var(--blue)}
.brand:hover{text-decoration:none}
.brand svg{display:block;width:28px;height:28px}
.brand i{font-style:normal;font-size:14px;letter-spacing:0;color:var(--ink-3);margin-left:2px;padding:2px 9px;border:1px solid var(--line);border-radius:999px;background:var(--card)}
.tabs{display:flex;gap:4px;align-self:stretch}
.tabs a{display:flex;align-items:center;padding:0 14px;color:var(--ink-2);font-size:16px;border-bottom:2px solid transparent;margin-bottom:-1px}
.tabs a:hover{color:var(--ink);text-decoration:none}
.tabs a[aria-current=page]{color:var(--ink);border-bottom-color:var(--blue)}
.who{margin-left:auto;display:flex;align-items:center;gap:14px;font-size:14px;color:var(--ink-2)}
.who form{display:inline}
.ghost{height:36px;padding:0 16px;border-radius:999px;border:1px solid var(--line);background:var(--card);cursor:pointer;font-size:14px;color:var(--ink)}
.ghost:hover{border-color:var(--axis)}

/* page head */
.head{display:flex;align-items:flex-end;justify-content:space-between;gap:24px;flex-wrap:wrap;padding:44px 0 26px}
h1{font-family:var(--f-head);font-weight:400;font-size:clamp(34px,4.4vw,52px);line-height:1.06;letter-spacing:-.01em}
.lede{color:var(--ink-2);font-size:16px;margin-top:10px;max-width:46em}
.range{display:inline-flex;padding:4px;gap:2px;border:1px solid var(--line);border-radius:999px;background:var(--card)}
.range a{height:34px;padding:0 15px;display:flex;align-items:center;border-radius:999px;color:var(--ink-2);font-size:14px}
.range a:hover{color:var(--ink);text-decoration:none}
.range a[aria-current=true]{background:var(--blue);color:#fff}
.rangebox{display:flex;flex-direction:column;align-items:flex-end;gap:7px}
.rangebox small{color:var(--ink-3);font-size:13px}

/* grid + cards */
.grid{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:16px;margin-bottom:16px}
.c3{grid-column:span 3}.c4{grid-column:span 4}.c5{grid-column:span 5}.c6{grid-column:span 6}.c7{grid-column:span 7}.c8{grid-column:span 8}.c12{grid-column:span 12}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:22px 24px;min-width:0}
.card h2{font-size:17px;font-weight:500;letter-spacing:-.1px}
.card .hint{color:var(--ink-2);font-size:14px;margin-top:4px;max-width:44em}
.card .body{margin-top:18px}
.more{display:inline-block;margin-top:14px;font-size:14px}
.sect{font-size:14px;color:var(--ink-3);margin:30px 0 12px}

/* today so far: the cream band with the mascot */
.today{position:relative;display:flex;align-items:center;gap:34px;flex-wrap:wrap;background:var(--cream);border-radius:22px;padding:22px 250px 22px 28px;margin-bottom:16px;overflow:hidden;min-height:112px}
.today h2{font-size:15px;font-weight:500;color:var(--ink-2);flex-basis:100%}
.today dl{display:flex;gap:38px;flex-wrap:wrap}
.today dt{font-size:14px;color:var(--ink-2);order:2;margin-top:2px}
.today dd{font-size:30px;font-weight:500;letter-spacing:-.6px;line-height:1.05}
.today dl>div{display:flex;flex-direction:column}
.today img{position:absolute;right:14px;top:50%;transform:translateY(-50%);width:236px;height:auto;pointer-events:none;-webkit-mask-image:radial-gradient(ellipse closest-side,#000 72%,transparent 100%);mask-image:radial-gradient(ellipse closest-side,#000 72%,transparent 100%)}

/* number tiles */
.stat .lab{font-size:14px;color:var(--ink-2)}
.stat .val{font-size:36px;font-weight:500;letter-spacing:-.9px;line-height:1.08;margin-top:8px}
.stat .val small{font-size:17px;font-weight:400;letter-spacing:0;color:var(--ink-3);margin-left:5px}
.stat .note{font-size:13.5px;color:var(--ink-2);margin-top:8px}
.stat .spark{display:block;width:100%;height:34px;margin-top:14px}
.hero{display:flex;flex-direction:column}
.hero .val{font-size:76px;letter-spacing:-2.6px;line-height:1;margin-top:10px}
.hero .lab{font-size:15px}
.hero .of{font-size:17px;color:var(--ink-2);margin-top:8px}
.hero .note{padding-top:16px}
.hero .spark{flex:1;min-height:48px;max-height:130px}
.dl{display:flex;align-items:baseline;gap:5px;font-size:13.5px;margin-top:8px;color:var(--ink-2)}
.dl svg{width:9px;height:9px;flex:none}
.dl.good{color:var(--up)}.dl.bad{color:var(--down)}
.tiles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}

/* charts */
.legend{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:13.5px;color:var(--ink-2);margin-bottom:12px}
.legend span{display:inline-flex;align-items:center;gap:7px}
.key{display:inline-block;width:14px;height:3px;border-radius:2px;flex:none}
.key.box{width:10px;height:10px;border-radius:3px}
.viz{position:relative;padding-left:38px}
.plot{position:relative;height:var(--h,210px);outline-offset:6px}
.plot svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible}
.plot .gl{stroke:var(--grid);stroke-width:1;vector-effect:non-scaling-stroke}
.plot .bl{stroke:var(--axis);stroke-width:1;vector-effect:non-scaling-stroke}
.plot .ln{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round;vector-effect:non-scaling-stroke}
.plot .ar{stroke:none;opacity:.1}
.yl{position:absolute;left:-38px;width:30px;text-align:right;font-size:12px;color:var(--ink-3);transform:translateY(50%);font-variant-numeric:tabular-nums}
.dot{position:absolute;width:10px;height:10px;border-radius:50%;border:2px solid var(--card);transform:translate(-50%,50%);pointer-events:none}
.xl{position:relative;height:22px;margin-top:8px}
.xl span{position:absolute;top:0;font-size:12px;color:var(--ink-3);transform:translateX(-50%);white-space:nowrap}
.xl span.first{transform:none}.xl span.last{transform:translateX(-100%)}
.cols{position:absolute;inset:0;display:flex;align-items:flex-end}
.col{flex:1;min-width:0;height:100%;display:flex;flex-direction:column-reverse;align-items:center;gap:2px;padding:0 1px}
.seg{width:100%;max-width:24px;min-height:0;flex:none}
.seg.cap{border-radius:4px 4px 0 0}
.col.on .seg{filter:brightness(.86)}
.cross{position:absolute;top:0;bottom:0;width:1px;background:var(--axis);pointer-events:none}
.tip{position:absolute;top:6px;z-index:5;min-width:132px;max-width:230px;background:var(--ink);color:#fff;border-radius:10px;padding:9px 12px;font-size:13px;pointer-events:none;line-height:1.4}
.tip b{display:block;font-weight:400;color:#C9C9CE;margin-bottom:3px}
.tip div{display:flex;align-items:center;gap:8px;white-space:nowrap}
.tip div strong{font-weight:500;margin-left:auto;padding-left:14px;font-variant-numeric:tabular-nums}
.tip .key{width:12px}
details.tbl{margin-top:14px;font-size:13.5px}
details.tbl summary{cursor:pointer;color:var(--ink-3);width:max-content;list-style:none;border-bottom:1px solid var(--line)}
details.tbl summary::-webkit-details-marker{display:none}
details.tbl summary:hover{color:var(--ink)}
details.tbl[open] summary{margin-bottom:10px}
details.tbl .scroll{max-height:260px;overflow:auto;border:1px solid var(--line);border-radius:12px}
table{width:100%;border-collapse:collapse;font-size:14px}
th{text-align:left;font-weight:400;color:var(--ink-3);font-size:13px;padding:9px 14px;border-bottom:1px solid var(--line);white-space:nowrap;background:var(--cream-2);position:sticky;top:0}
td{padding:9px 14px;border-bottom:1px solid var(--grid);color:var(--ink);font-variant-numeric:tabular-nums}
tr:last-child td{border-bottom:0}
th.r,td.r{text-align:right}
td.dim{color:var(--ink-3)}
td small{display:block;color:var(--ink-3);font-size:12.5px;margin-top:1px}
td.r{white-space:nowrap}
.frame{border:1px solid var(--line);border-radius:12px;overflow-x:auto}

/* ranked bars */
.bars{display:grid;gap:11px}
.bar{display:grid;grid-template-columns:minmax(0,var(--lw,38%)) minmax(0,1fr) max-content;align-items:center;gap:12px;font-size:14px}
.bar .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bar .tr{height:10px;background:var(--grid);border-radius:0 4px 4px 0}
.bar .fl{display:block;height:100%;background:var(--s1);border-radius:0 4px 4px 0;min-width:2px}
.bar .fl.zero{min-width:0}
.bar .ct{font-variant-numeric:tabular-nums;text-align:right;white-space:nowrap}
.bar .ct small{color:var(--ink-3);font-size:13px;margin-left:6px}
.bars.steps .bar{--lw:46%}
.bars.two{grid-template-columns:repeat(2,minmax(0,1fr));column-gap:44px;grid-auto-flow:column;grid-template-rows:repeat(var(--rows,11),auto)}
.callout{font-size:14px;color:var(--ink-2);margin-top:18px;padding-top:14px;border-top:1px solid var(--grid)}
.callout b{font-weight:500;color:var(--ink)}
.defs{margin-top:18px;padding-top:14px;border-top:1px solid var(--grid);display:grid;gap:8px;font-size:14px;color:var(--ink-2)}
.defs b{font-weight:500;color:var(--ink)}
.stack{display:grid;gap:16px;align-content:start}
.empty{color:var(--ink-3);font-size:14px;padding:10px 0}

/* one whole, split into parts */
.split{display:flex;gap:2px;height:28px}
.split span{display:flex;align-items:center;padding:0 9px;border-radius:4px;color:#fff;font-size:13px;min-width:3px;white-space:nowrap;overflow:hidden}
.split span.dark{color:var(--ink)}
.splitkey{display:grid;gap:9px;margin-top:16px;font-size:14px}
.splitkey div{display:flex;align-items:center;gap:9px}
.splitkey strong{font-weight:500;margin-left:auto;font-variant-numeric:tabular-nums}
.splitkey small{color:var(--ink-3);font-size:13px;min-width:38px;text-align:right}

/* notices */
.note-card{display:flex;align-items:center;gap:26px;background:var(--cream);border-radius:22px;padding:26px 30px;margin-bottom:16px}
.note-card h2{font-family:var(--f-head);font-weight:400;font-size:26px;line-height:1.15}
.note-card p{color:var(--ink-2);margin-top:8px;max-width:48em}
.flag{font-size:13.5px;color:var(--ink-2);background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 14px;margin-bottom:16px}
.foot{color:var(--ink-3);font-size:13px;padding:26px 0 56px}

/* sign in */
.auth{display:grid;grid-template-columns:minmax(0,1.05fr) minmax(0,1fr);min-height:100vh}
.auth .art{background:var(--cream);display:flex;flex-direction:column;padding:26px 34px;position:relative;overflow:hidden}
.auth .art .pic{flex:1;display:flex;align-items:center;justify-content:center}
.auth .art img{width:min(78%,520px);height:auto;-webkit-mask-image:radial-gradient(closest-side,#000 80%,transparent 100%);mask-image:radial-gradient(closest-side,#000 80%,transparent 100%)}
.auth .art p{color:var(--ink-2);font-size:15px;max-width:30em}
.auth .panel{display:flex;align-items:center;justify-content:center;padding:40px 28px}
.auth form,.auth .msg{width:100%;max-width:380px}
.auth h1{font-size:clamp(36px,4vw,48px)}
.auth .lede{font-size:16px;margin:12px 0 30px}
.field{display:block;margin-bottom:16px}
.field span{display:block;font-size:14px;color:var(--ink-2);margin-bottom:7px}
.field input{width:100%;height:50px;border:1px solid var(--line);border-radius:14px;background:var(--card);padding:0 16px;font-size:16px}
.field input:focus{outline:none;border-color:var(--blue);box-shadow:0 0 0 4px var(--blue-soft)}
.btn{display:inline-flex;align-items:center;justify-content:center;width:100%;height:50px;border:0;border-radius:14px;background:var(--blue);color:#fff;font-size:17px;cursor:pointer;transition:background .15s;margin-top:6px}
.btn:hover{background:var(--blue-hover)}
.err{background:#FBECEA;color:#8F1F1F;border-radius:12px;padding:11px 14px;font-size:14.5px;margin-bottom:18px}
.auth .small{color:var(--ink-3);font-size:13.5px;margin-top:22px;line-height:1.5}

@media(max-width:980px){
  .c3,.c4,.c5,.c6,.c7,.c8{grid-column:span 12}
  .top .wrap{gap:14px;height:auto;flex-wrap:wrap;padding-top:10px}
  .tabs{order:3;flex-basis:100%;height:44px;margin:0 -8px}
  .who span{display:none}
  .head{padding-top:30px}
  .rangebox{align-items:flex-start}
  .today{padding-right:28px}.today img{display:none}
  .auth{grid-template-columns:1fr}
  .auth .art{min-height:0;padding:20px 24px 8px}
  .auth .art .pic img{width:210px}
  .auth .art p{display:none}
  .auth .panel{align-items:flex-start;padding-top:18px}
}
@media(max-width:560px){
  :root{--pad:18px}
  .tiles{grid-template-columns:1fr}
  .hero .val{font-size:60px}
  .today dl{gap:22px}
  .bar{--lw:46%}
  .xl span.thin{display:none}
  .bars.two{grid-template-columns:1fr;grid-auto-flow:row;grid-template-rows:none}
}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}
"""

MARK = ('<svg viewBox="0 0 100 100" aria-hidden="true"><circle cx="50" cy="50" r="48" fill="currentColor"/>'
        '<circle cx="63" cy="61" r="8.6" fill="#fff"/></svg>')
_UP = '<svg viewBox="0 0 10 10" aria-hidden="true"><path d="M5 1 9.5 9h-9z" fill="currentColor"/></svg>'
_DOWN = '<svg viewBox="0 0 10 10" aria-hidden="true"><path d="M5 9 .5 1h9z" fill="currentColor"/></svg>'

# One readout for every chart on the page: the nearest day under the pointer (or the arrow
# keys), every series at that day. Names and values go in with textContent.
CHART_JS = """<script>
(function(){
  document.querySelectorAll('[data-chart]').forEach(function(el){
    var d; try { d = JSON.parse(el.getAttribute('data-chart')); } catch (e) { return; }
    var plot = el.querySelector('.plot'), n = d.labels.length, cur = -1;
    if (!plot || !n) return;
    var tip = document.createElement('div'); tip.className = 'tip'; tip.hidden = true; plot.appendChild(tip);
    var cross = null;
    if (d.kind === 'line') { cross = document.createElement('div'); cross.className = 'cross'; cross.hidden = true; plot.appendChild(cross); }
    var cols = plot.querySelectorAll('.col');
    function at(i){ return d.kind === 'line' ? (n > 1 ? i / (n - 1) : .5) : (i + .5) / n; }
    function show(i){
      i = Math.max(0, Math.min(n - 1, i)); if (i === cur) return; cur = i;
      tip.textContent = '';
      var h = document.createElement('b'); h.textContent = d.labels[i]; tip.appendChild(h);
      d.series.forEach(function(s){
        var row = document.createElement('div'), k = document.createElement('span'), nm = document.createElement('span'), v = document.createElement('strong');
        k.className = 'key'; k.style.background = s.color; nm.textContent = s.name;
        v.textContent = Number(s.values[i]).toLocaleString('en-US') + (d.unit || '');
        row.appendChild(k); row.appendChild(nm); row.appendChild(v); tip.appendChild(row);
      });
      var x = at(i) * 100; tip.hidden = false;
      if (x > 55) { tip.style.left = ''; tip.style.right = 'calc(' + (100 - x) + '% + 12px)'; }
      else { tip.style.right = ''; tip.style.left = 'calc(' + x + '% + 12px)'; }
      if (cross) { cross.hidden = false; cross.style.left = x + '%'; }
      cols.forEach(function(c, j){ c.classList.toggle('on', j === i); });
    }
    function hide(){ cur = -1; tip.hidden = true; if (cross) cross.hidden = true; cols.forEach(function(c){ c.classList.remove('on'); }); }
    plot.addEventListener('pointermove', function(e){
      var r = plot.getBoundingClientRect(), x = (e.clientX - r.left) / r.width;
      show(d.kind === 'line' ? Math.round(x * (n - 1)) : Math.floor(x * n));
    });
    plot.addEventListener('pointerleave', hide);
    plot.addEventListener('focus', function(){ show(n - 1); });
    plot.addEventListener('blur', hide);
    plot.addEventListener('keydown', function(e){
      if (e.key === 'ArrowLeft') { show((cur < 0 ? n : cur) - 1); e.preventDefault(); }
      else if (e.key === 'ArrowRight') { show(cur + 1); e.preventDefault(); }
      else if (e.key === 'Escape') hide();
    });
  });
})();
</script>"""


# ── words and numbers ─────────────────────────────────────────────────────────

def num(v) -> str:
    """1284 → 1,284 · 12900 → 12.9K · None → —"""
    if v is None:
        return "—"
    v = float(v)
    if abs(v) >= 1_000_000:
        return f"{v / 1_000_000:.1f}M".replace(".0M", "M")
    if abs(v) >= 10_000:
        return f"{v / 1000:.1f}K".replace(".0K", "K")
    return f"{int(round(v)):,}"


def pct(part, whole) -> str:
    """A share as a whole percent. Something that is there but rounds to nothing reads "<1%",
    not "0%"."""
    if not whole:
        return "—"
    share = round(100.0 * part / whole)
    return "<1%" if share == 0 and part > 0 else f"{share}%"


def seconds(s) -> str:
    """14 → 14s · 95 → 1m 35s · None → —"""
    if s is None:
        return "—"
    s = int(round(float(s)))
    return f"{s}s" if s < 60 else f"{s // 60}m {s % 60:02d}s"


def span_words(days: int) -> str:
    return RANGE_LABELS.get(days, f"{days} days")


def day_label(key: str, long: bool = False) -> str:
    d = datetime.strptime(key, "%Y-%m-%d")
    return d.strftime("%a, %b %-d") if long else d.strftime("%b %-d")


def delta(cur, prev, days: int, *, good: str = "up", unit: str = "") -> str:
    """The change from the same number of days before: an arrow, how much, against what.
    `good` says which direction is good news (up | down | none); colour follows that, and the
    arrow and the words carry it without colour. `unit` = "pts" for a rate, "s" for seconds."""
    if prev is None or cur is None:
        return ""
    before = f"the {span_words(days)} before"
    diff = cur - prev
    if diff == 0:
        return f'<div class="dl">same as {escape(before)}</div>'
    if unit:
        amount = f"{abs(round(diff))}{' ' if unit == 'pts' else ''}{unit}"
    elif prev == 0:
        amount = None
    else:
        amount = f"{abs(round(100.0 * diff / prev))}%"
    up = diff > 0
    tone = "" if good == "none" else ("good" if up == (good == "up") else "bad")
    said = "up" if up else "down"
    if amount is None:
        words = f"from none in {before}"
    elif not unit and abs(diff) >= 5 * abs(prev):
        # Past a sixfold change a percentage stops meaning anything ("3669%"): say the old number.
        words = f"from {num(prev)} in {before}"
    else:
        words = f"{amount} vs {before}"
    return f'<div class="dl {tone}">{_UP if up else _DOWN}<span><span class="sr">{said} </span>{escape(words)}</span></div>'


# ── tiles ─────────────────────────────────────────────────────────────────────

def sparkline(values) -> str:
    vals = [float(v or 0) for v in values or []]
    if len(vals) < 2 or not any(vals):
        return ""
    top = max(vals)
    pts = " ".join(f"{i / (len(vals) - 1) * 100:.2f},{92 - v / top * 84:.2f}" for i, v in enumerate(vals))
    return (f'<svg class="spark" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">'
            f'<polyline points="{pts}" fill="none" stroke="var(--quiet)" stroke-width="2" stroke-linejoin="round" '
            f'stroke-linecap="round" vector-effect="non-scaling-stroke"/></svg>')


def stat(label: str, value, *, unit: str = "", note: str = "", change: str = "", spark=None, span: str = "") -> str:
    """One number: what it is, the number, how it moved, one line on what it counts.
    `change` is delta()'s HTML; `note` is plain text."""
    u = f"<small>{escape(unit)}</small>" if unit else ""
    cls = f"card stat {span}".strip()
    return (f'<div class="{cls}"><div class="lab">{escape(label)}</div><div class="val">{escape(value)}{u}</div>{change}'
            + (f'<div class="note">{escape(note)}</div>' if note else "") + sparkline(spark) + "</div>")


def hero(label: str, value, *, of: str = "", change: str = "", note: str = "", spark=None, span: str = "c5") -> str:
    """The one number the page leads with."""
    return (f'<div class="card stat hero {span}"><div class="lab">{escape(label)}</div><div class="val">{escape(value)}</div>'
            + (f'<div class="of">{escape(of)}</div>' if of else "") + change + sparkline(spark)
            + (f'<div class="note">{escape(note)}</div>' if note else "") + "</div>")


def card(title: str, body: str, *, hint: str = "", span: str = "c6", more: tuple | None = None) -> str:
    link = f'<a class="more" href="{escape(more[1])}">{escape(more[0])} →</a>' if more else ""
    return (f'<section class="card {span}"><h2>{escape(title)}</h2>'
            + (f'<p class="hint">{escape(hint)}</p>' if hint else "") + f'<div class="body">{body}</div>{link}</section>')


def grid(*cells: str) -> str:
    return '<div class="grid">' + "".join(cells) + "</div>"


# ── charts ────────────────────────────────────────────────────────────────────

def _axis(top: float) -> tuple[float, list[float]]:
    """A round top for the y axis and at most five ticks under it."""
    if top <= 0:
        return 1.0, [0, 1]
    mag = 10 ** math.floor(math.log10(top))
    for m in (1, 2, 5, 10, 20, 50):
        step = m * mag / 10 if mag >= 10 else m * mag
        if step >= 1 and math.ceil(top / step) <= 4:
            n = math.ceil(top / step)
            return step * n, [step * i for i in range(n + 1)]
    step = math.ceil(top / 4)
    return step * 4, [step * i for i in range(5)]


def _x_labels(labels: list[str], pos) -> str:
    n = len(labels)
    if not n:
        return ""
    every = max(1, math.ceil(n / 7))
    shown = sorted({i for i in range(n - 1, -1, -every)})
    out = []
    for k, i in enumerate(shown):
        edge = "first" if (i == 0 and n > 1) else ("last" if i == n - 1 and n > 1 else "")
        # Every other label, counting back from the newest day, steps aside on a phone.
        thin = "thin" if (len(shown) - 1 - k) % 2 else ""
        cls = " ".join(c for c in (edge, thin) if c)
        out.append(f'<span class="{cls}" style="left:{pos(i) * 100:.2f}%">{escape(labels[i])}</span>')
    return '<div class="xl" aria-hidden="true">' + "".join(out) + "</div>"


def _legend(series, box=False) -> str:
    if len(series) < 2:
        return ""
    return '<div class="legend">' + "".join(
        f'<span><i class="key{" box" if box else ""}" style="background:{SERIES[s["color"]]}"></i>{escape(s["name"])}</span>'
        for s in series) + "</div>"


def _table_twin(series, tips, first_col="Day", unit="") -> str:
    head = f"<tr><th>{escape(first_col)}</th>" + "".join(f'<th class="r">{escape(s["name"])}</th>' for s in series) + "</tr>"
    rows = "".join(
        f"<tr><td>{escape(t)}</td>" + "".join(f'<td class="r">{escape(num(s["values"][i]))}{escape(unit)}</td>' for s in series) + "</tr>"
        for i, t in reversed(list(enumerate(tips))))
    return f'<details class="tbl"><summary>Show as table</summary><div class="scroll"><table>{head}{rows}</table></div></details>'


def _payload(kind, series, tips, unit) -> str:
    data = {"kind": kind, "labels": tips, "unit": unit,
            "series": [{"name": s["name"], "color": SERIES[s["color"]], "values": [float(v or 0) for v in s["values"]]} for s in series]}
    return str(escape(json.dumps(data)))


def _frame(kind, series, tips, unit, top, ticks, inner, xlab, height, summary, box=False) -> str:
    ylabels = "".join(f'<span class="yl" style="bottom:{t / top * 100:.2f}%">{escape(num(t))}</span>' for t in ticks)
    grid_lines = "".join(
        f'<line class="{"bl" if t == 0 else "gl"}" x1="0" x2="100" y1="{100 - t / top * 100:.2f}" y2="{100 - t / top * 100:.2f}"/>' for t in ticks)
    return (_legend(series, box)
            + f'<div class="viz" data-chart="{_payload(kind, series, tips, unit)}">'
            + f'<div class="plot" style="--h:{int(height)}px" tabindex="0" role="img" aria-label="{escape(summary)}">{ylabels}'
            + f'<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">{grid_lines}{inner[0]}</svg>{inner[1]}</div>'
            + xlab + "</div>" + _table_twin(series, tips, unit=unit))


def line_chart(series: list[dict], day_keys: list[str], *, height: int = 210, unit: str = "", what: str = "") -> str:
    """Lines over days. series = [{"name", "color": s1|s2|s3, "values"}]; the first one gets a
    faint fill. `what` finishes the sentence a screen reader hears."""
    n = len(day_keys)
    if not n or not any(any(s["values"]) for s in series):
        return '<p class="empty">Nothing to draw for these days yet.</p>'
    top, ticks = _axis(max(max(s["values"] or [0]) for s in series))

    def x(i):
        return i / (n - 1) if n > 1 else 0.5

    paths, dots = [], []
    for k, s in enumerate(series):
        pts = [(x(i) * 100, 100 - (v or 0) / top * 100) for i, v in enumerate(s["values"])]
        d = "M" + " L".join(f"{px:.2f} {py:.2f}" for px, py in pts)
        colour = SERIES[s["color"]]
        if k == 0:
            paths.append(f'<path class="ar" d="{d} L{pts[-1][0]:.2f} 100 L{pts[0][0]:.2f} 100 Z" fill="{colour}"/>')
        paths.append(f'<path class="ln" d="{d}" stroke="{colour}"/>')
        dots.append(f'<span class="dot" style="left:{pts[-1][0]:.2f}%;bottom:{100 - pts[-1][1]:.2f}%;background:{colour}"></span>')
    tips = [day_label(k, long=True) for k in day_keys]
    summary = f"Line chart of {what or series[0]['name'].lower()} for each of the last {n} days. The same numbers are in the table below."
    return _frame("line", series, tips, unit, top, ticks, ("".join(paths), "".join(dots)),
                  _x_labels([day_label(k) for k in day_keys], x), height, summary)


def column_chart(series: list[dict], day_keys: list[str], *, height: int = 190, unit: str = "", what: str = "") -> str:
    """Columns over days; more than one series stacks, first series at the bottom."""
    n = len(day_keys)
    totals = [sum((s["values"][i] or 0) for s in series) for i in range(n)]
    if not n or not any(totals):
        return '<p class="empty">Nothing to draw for these days yet.</p>'
    top, ticks = _axis(max(totals))
    cols = []
    for i in range(n):
        segs = [(s, s["values"][i] or 0) for s in series if (s["values"][i] or 0) > 0]
        inner = "".join(
            f'<span class="seg{" cap" if j == len(segs) - 1 else ""}" style="height:{v / top * 100:.2f}%;background:{SERIES[s["color"]]}"></span>'
            for j, (s, v) in enumerate(segs))
        cols.append(f'<div class="col">{inner}</div>')
    tips = [day_label(k, long=True) for k in day_keys]
    summary = f"Column chart of {what or series[0]['name'].lower()} for each of the last {n} days. The same numbers are in the table below."
    return _frame("cols", series, tips, unit, top, ticks, ("", '<div class="cols">' + "".join(cols) + "</div>"),
                  _x_labels([day_label(k) for k in day_keys], lambda i: (i + 0.5) / n), height, summary, box=True)


def bar_list(rows: list[dict], *, share_of: float | None = None, empty: str = "Nothing here for these days yet.",
             limit: int = 8, cls: str = "", two_columns: bool = False) -> str:
    """Ranked bars, one hue: rows = [{"label", "count", "note"?}], longest bar = the largest.
    `share_of` adds each row's share of that total after its count."""
    rows = [r for r in rows if r.get("count") is not None][:limit]
    if not rows or not any(r["count"] for r in rows):
        return f'<p class="empty">{escape(empty)}</p>'
    top = max(r["count"] for r in rows) or 1
    out = []
    for r in rows:
        w = r["count"] / top * 100
        extra = r.get("note") or (pct(r["count"], share_of) if share_of else "")
        out.append(
            f'<div class="bar"><span class="nm" title="{escape(r["label"])}">{escape(r["label"])}</span>'
            f'<span class="tr"><span class="fl{" zero" if not r["count"] else ""}" style="width:{w:.1f}%"></span></span>'
            f'<span class="ct">{escape(num(r["count"]))}' + (f"<small>{escape(extra)}</small>" if extra else "") + "</span></div>")
    if two_columns:      # down the first column, then the second
        return f'<div class="bars two {escape(cls)}" style="--rows:{(len(out) + 1) // 2}">' + "".join(out) + "</div>"
    return f'<div class="bars {escape(cls)}">' + "".join(out) + "</div>"


def funnel(steps: list[dict], empty: str = "No one started in these days.", callout: bool = False) -> str:
    """Steps in order, each with its share of the first: [{"step", "count"}]. `callout` adds a
    line naming the step that loses the most."""
    if not steps or not steps[0]["count"]:
        return f'<p class="empty">{escape(empty)}</p>'
    first = steps[0]["count"]
    rows = [{"label": s["step"], "count": s["count"], "note": "" if i == 0 else pct(s["count"], first)} for i, s in enumerate(steps)]
    out = bar_list(rows, cls="steps", limit=len(rows))
    drops = [(steps[i - 1]["count"] - steps[i]["count"], i) for i in range(1, len(steps))]
    lost, i = max(drops) if drops else (0, 0)
    if callout and lost > 0:
        out += (f'<p class="callout"><b>Biggest drop:</b> {escape(num(lost))} of {escape(num(steps[i - 1]["count"]))} stop between '
                f'“{escape(steps[i - 1]["step"].lower())}” and “{escape(steps[i]["step"].lower())}”.</p>')
    return out


def segmented(parts: list[dict], empty: str = "No one yet.") -> str:
    """One whole split into parts: [{"label", "count", "color": s1|s2|s3|quiet}]. The share is
    printed on a block that has room for it; names and counts are in the key underneath."""
    parts = [p for p in parts if p.get("count")]
    whole = sum(p["count"] for p in parts)
    if not whole:
        return f'<p class="empty">{escape(empty)}</p>'
    blocks = "".join(
        f'<span class="{"dark" if p["color"] in ("quiet", "s2") else ""}" style="flex:{p["count"]} 1 0;background:{SERIES[p["color"]]}">'
        + (pct(p["count"], whole) if p["count"] / whole >= 0.12 else "") + "</span>" for p in parts)
    key = "".join(
        f'<div><i class="key box" style="background:{SERIES[p["color"]]}"></i>{escape(p["label"])}'
        f'<strong>{escape(num(p["count"]))}</strong><small>{pct(p["count"], whole)}</small></div>' for p in parts)
    label = ", ".join(f'{p["label"]} {p["count"]}' for p in parts)
    return f'<div class="split" role="img" aria-label="{escape(label)}">{blocks}</div><div class="splitkey">{key}</div>'


def table(head: list[str] | None, rows: list[list], *, right_from: int = 1) -> str:
    """A plain table; columns from `right_from` on are numbers and sit right. No `head` = no
    header row. A cell that is already Markup is used as it is."""
    th = "".join(f'<th class="{"r" if i >= right_from else ""}">{escape(h)}</th>' for i, h in enumerate(head or []))
    body = "".join(
        "<tr>" + "".join(f'<td class="{"r" if i >= right_from else ""}{" dim" if str(c) == "—" else ""}">{escape(c)}</td>'
                         for i, c in enumerate(r)) + "</tr>" for r in rows)
    return f'<div class="frame"><table>{"<tr>" + th + "</tr>" if th else ""}{body}</table></div>'


# ── shells ────────────────────────────────────────────────────────────────────

def _head(title: str) -> str:
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
            '<meta name="robots" content="noindex, nofollow"><meta name="referrer" content="same-origin">'
            f'<title>{escape(title)} · cued team</title>'
            '<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22%3E'
            '%3Ccircle cx=%2250%22 cy=%2250%22 r=%2250%22 fill=%22%23006EFD%22/%3E%3Ccircle cx=%2262.5%22 cy=%2260.5%22 r=%2211%22 fill=%22%23fff%22/%3E%3C/svg%3E">'
            f'<style>{CSS.replace("__BASE__", BASE)}</style></head>')


def _with_days(path: str, days: int, default: int) -> str:
    return path if days == default else f"{path}?days={days}"


def page(member_name: str, active: str, headline: str, lede: str, body: str, *, days: int, default_days: int,
         path: str, stamp: str = "") -> str:
    """A signed-in page. `headline` is the lowercase line with its period; `body` is already HTML."""
    here, on = ' aria-current="page"', ' aria-current="true"'
    tabs = "".join(
        f'<a href="{escape(_with_days(href, days, default_days))}"{here if key == active else ""}>{escape(label)}</a>'
        for key, label, href in NAV)
    chips = "".join(
        f'<a href="{escape(_with_days(path, d, default_days))}"{on if d == days else ""}>{escape(lbl)}</a>'
        for d, lbl in RANGE_LABELS.items())
    return (_head(headline.rstrip(".").capitalize()) + '<body><header class="top"><div class="wrap">'
            f'<a class="brand" href="{BASE}" aria-label="cued team, overview">{MARK}<span>cued</span><i>team</i></a>'
            f'<nav class="tabs" aria-label="Pages">{tabs}</nav>'
            f'<div class="who"><span>{escape(member_name)}</span>'
            f'<form method="post" action="{BASE}/logout"><button class="ghost" type="submit">Sign out</button></form></div>'
            '</div></header><main class="wrap">'
            f'<div class="head"><div><h1>{escape(headline)}</h1><p class="lede">{escape(lede)}</p></div>'
            f'<div class="rangebox"><nav class="range" aria-label="Days shown">{chips}</nav>'
            f'<small>whole days, Pacific time, ending yesterday</small></div></div>{body}'
            f'<p class="foot">{escape(stamp)}</p></main>{CHART_JS}</body></html>')


def field(label: str, name: str, kind: str = "text", *, value: str = "", autocomplete: str = "", autofocus: bool = False) -> str:
    """One labelled input for the sign-in screens."""
    extra = (f' autocomplete="{escape(autocomplete)}"' if autocomplete else "") + (" autofocus" if autofocus else "")
    return (f'<label class="field"><span>{escape(label)}</span>'
            f'<input type="{escape(kind)}" name="{escape(name)}" value="{escape(value)}" required{extra}></label>')


def auth_page(title: str, headline: str, lede: str, fields: str, button: str, *, action: str,
              error: str = "", small: str = "") -> str:
    """The sign-in / set-your-password screen: the mascot with the lock on cream, the form
    beside it. `fields` is field() output; everything else is plain text."""
    err = f'<div class="err" role="alert">{escape(error)}</div>' if error else ""
    note = f'<p class="small">{escape(small)}</p>' if small else ""
    form = (f'<form method="post" action="{escape(action)}"><h1>{escape(headline)}</h1><p class="lede">{escape(lede)}</p>'
            f'{err}{fields}<button class="btn" type="submit">{escape(button)}</button>{note}</form>') if fields else (
            f'<div class="msg"><h1>{escape(headline)}</h1><p class="lede">{escape(lede)}</p>{note}</div>')
    return (_head(title) + '<body><div class="auth"><div class="art">'
            f'<a class="brand" href="{BASE}/login" aria-label="cued team">{MARK}<span>cued</span><i>team</i></a>'
            '<div class="pic"><img src="/static/team/cued-lock.jpg" width="1100" height="869" '
            'alt="cued, a round white mascot, holding a blue padlock with a finger to its lips"></div>'
            '<p>The numbers behind cued, for the people building it. No names, no messages.</p></div>'
            f'<div class="panel">{form}</div></div></body></html>')
