"""One shell for every admin page (2026-12-16 console redesign).

Before this, the console had three separate chromes: the dashboard's own sidebar, the debug
pages' top bar (admin_system._SHELL) and a bare "← Dashboard" link on the person page, each
with its own copy of the colours, and two of them couldn't reach each other's pages. This
module is the shared layer:

  TOKENS_CSS   the colour/type tokens. Light by default (a neutral app grey, the brand blue
               #006EFD as the one accent), dark under html[data-theme=dark]; the choice is
               the system's until the toggle sets it (localStorage 'cued-admin-theme').
  SHELL_CSS    the sidebar, the search box and the shared components (stat cards, tables,
               badges, buttons) under the class names the debug pages already used, so
               those pages take the new look without being rewritten.
  nav_html()   the sidebar: People (home, people, messages, meals, waitlist, archived) · Growth
               (retention, by hour, adoption, insights, referrals) · Fix (system, heartbeat, memory
               jobs) · Money (costs, the classic dashboard) · Team (logins for the team dashboard).
  kpi()        a big number box: label, coloured number, what it counts, why it matters.
  SHELL_JS     theme toggle + the global person search ("/" focuses it; it asks
               /admin/search and jumps to /admin/user/<id>).
  page()       wraps a body in all of the above, for the new pages.

The palette lives here and nowhere else; a page that needs a colour uses a token.
"""
from __future__ import annotations

from markupsafe import Markup, escape

TOKENS_CSS = """
:root{color-scheme:light;
  --bg:#F4F4F2;--bg2:#FFFFFF;--surface:#F8F8F6;--card:#FFFFFF;--border:#E3E3DF;--border2:#D6D6D1;
  --text:#16161A;--text2:#4E4E56;--text3:#6B6B73;
  --accent:#006EFD;--accent-ink:#FFFFFF;--accent-soft:rgba(0,110,253,.09);
  --green:#16834A;--yellow:#A86A00;--red:#D1342B;--blue:#006EFD;
  --green-soft:rgba(22,131,74,.1);--yellow-soft:rgba(168,106,0,.11);--red-soft:rgba(209,52,43,.09);
  --shadow:0 1px 2px rgba(20,20,26,.04);
  --font:-apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",system-ui,sans-serif;
  --mono:ui-monospace,SFMono-Regular,Menlo,monospace;
  --side:232px}
html[data-theme=dark]{color-scheme:dark;
  --bg:#0B0B0D;--bg2:#111114;--surface:#17171B;--card:#151518;--border:#26262B;--border2:#34343A;
  --text:#F2F2F4;--text2:#B0B0B8;--text3:#8A8A93;
  --accent:#3D8BFF;--accent-ink:#FFFFFF;--accent-soft:rgba(61,139,255,.14);
  --green:#30C26A;--yellow:#E8B931;--red:#FF6259;--blue:#3D8BFF;
  --green-soft:rgba(48,194,106,.13);--yellow-soft:rgba(232,185,49,.13);--red-soft:rgba(255,98,89,.13);
  --shadow:none}
"""

SHELL_CSS = """
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:var(--font);background:var(--bg);color:var(--text);min-height:100vh;-webkit-font-smoothing:antialiased;font-size:14px}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
button,input,select,textarea{font:inherit;color:inherit}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.num,td,.stat-val,.stat-value{font-variant-numeric:tabular-nums}

/* layout: sidebar + main */
.shell{display:flex;min-height:100vh}
.side{position:sticky;top:0;height:100vh;flex:none;width:var(--side);background:var(--bg2);border-right:1px solid var(--border);display:flex;flex-direction:column;padding:16px 12px;overflow-y:auto}
.side .brand{display:flex;align-items:center;gap:8px;padding:4px 10px 18px;color:var(--text);font-weight:600;font-size:15px}
.side .brand svg{width:22px;height:22px;color:var(--accent)}
.side .brand small{font-weight:400;color:var(--text3);font-size:13px}
.side .grp{font-size:12px;color:var(--text3);padding:16px 10px 6px}
.side a.nv{display:flex;align-items:center;justify-content:space-between;gap:8px;height:34px;padding:0 10px;border-radius:8px;color:var(--text2);font-size:14px}
.side a.nv:hover{background:var(--surface);color:var(--text);text-decoration:none}
.side a.nv.here{background:var(--accent-soft);color:var(--accent);font-weight:600}
.side a.nv .ct{font-size:12px;color:var(--text3);font-weight:500}
.side .foot{margin-top:auto;padding:16px 10px 0;display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12px;color:var(--text3)}
.theme-btn{border:1px solid var(--border);background:var(--card);border-radius:8px;height:30px;padding:0 10px;cursor:pointer;font-size:12px;color:var(--text2)}
.theme-btn:hover{border-color:var(--border2);color:var(--text)}
.main{flex:1;min-width:0}
.topline{position:sticky;top:0;z-index:20;display:flex;align-items:center;gap:12px;padding:12px 32px;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);border-bottom:1px solid var(--border)}
.search{position:relative;flex:1;max-width:460px}
.search input{width:100%;height:36px;border:1px solid var(--border);background:var(--card);border-radius:10px;padding:0 12px 0 34px;font-size:14px}
.search input:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.search svg{position:absolute;left:11px;top:10px;width:16px;height:16px;color:var(--text3)}
.search kbd{position:absolute;right:10px;top:8px;font-family:var(--mono);font-size:11px;color:var(--text3);border:1px solid var(--border);border-radius:5px;padding:1px 6px;background:var(--surface)}
.search .res{position:absolute;left:0;right:0;top:42px;background:var(--card);border:1px solid var(--border);border-radius:12px;box-shadow:0 12px 32px rgba(0,0,0,.12);overflow:hidden;display:none}
.search .res.on{display:block}
.search .res a{display:flex;justify-content:space-between;gap:12px;padding:10px 14px;color:var(--text);border-top:1px solid var(--border)}
.search .res a:first-child{border-top:0}
.search .res a.sel,.search .res a:hover{background:var(--accent-soft);text-decoration:none}
.search .res .meta{color:var(--text3);font-size:12px}
.search .res .none{padding:12px 14px;color:var(--text3);font-size:13px}
.topline .stamp{margin-left:auto;font-size:12px;color:var(--text3);white-space:nowrap}
.content{padding:28px 32px 64px;max-width:1280px}
h1{font-size:24px;font-weight:600;letter-spacing:-.3px}
.sub{color:var(--text3);font-size:14px;margin:6px 0 28px}

/* shared components (class names the debug pages already use) */
.section{margin-bottom:36px}
.section-title{font-size:15px;font-weight:600;color:var(--text);margin-bottom:12px;display:flex;align-items:baseline;gap:10px}
.section-title .hint{font-size:13px;font-weight:400;color:var(--text3)}
.section-title::after{display:none}
.grid{display:grid;gap:12px;margin-bottom:20px}
.grid-4{grid-template-columns:repeat(4,minmax(0,1fr))}.grid-3{grid-template-columns:repeat(3,minmax(0,1fr))}.grid-5{grid-template-columns:repeat(5,minmax(0,1fr))}
.stat-card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:16px 18px;box-shadow:var(--shadow)}
.stat-label{font-size:13px;color:var(--text3);margin-bottom:8px;text-transform:none;letter-spacing:0}
.stat-val{font-size:26px;font-weight:600;letter-spacing:-.5px;line-height:1.1}
.stat-sub{font-size:12px;color:var(--text3);margin-top:6px}
.green{color:var(--green)}.yellow{color:var(--yellow)}.red{color:var(--red)}.blue{color:var(--blue)}.accent{color:var(--accent)}
.table-wrap{background:var(--card);border:1px solid var(--border);border-radius:12px;overflow-x:auto;box-shadow:var(--shadow)}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th{text-align:left;color:var(--text3);font-size:12px;font-weight:500;text-transform:none;letter-spacing:0;padding:10px 14px;border-bottom:1px solid var(--border);white-space:nowrap;background:var(--surface)}
td{padding:10px 14px;border-bottom:1px solid var(--border);color:var(--text2);vertical-align:top}
tr:last-child td{border-bottom:none}
tr.clickable{cursor:pointer}tr.clickable:hover td{background:var(--accent-soft)}
.badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:500;white-space:nowrap}
.badge-green{background:var(--green-soft);color:var(--green)}
.badge-yellow{background:var(--yellow-soft);color:var(--yellow)}
.badge-red{background:var(--red-soft);color:var(--red)}
.badge-gray{background:var(--surface);color:var(--text3);box-shadow:inset 0 0 0 1px var(--border)}
.badge-blue,.badge-accent{background:var(--accent-soft);color:var(--accent)}
.empty{color:var(--text3);font-size:14px;padding:24px;text-align:center}
.mono{font-family:var(--mono);font-size:12px}
.prewrap{white-space:pre-wrap;word-break:break-word}
.flag-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:8px}
.flag{display:flex;justify-content:space-between;align-items:center;background:var(--card);border:1px solid var(--border);border-radius:8px;padding:9px 14px;font-size:13px}
.flag .fname{font-family:var(--mono);font-size:12px;color:var(--text2)}
.info-card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:16px 20px;margin-bottom:12px}
.info-card h3{font-size:13px;font-weight:600;color:var(--text2);text-transform:none;letter-spacing:0;margin-bottom:10px}
.btn{display:inline-flex;align-items:center;gap:6px;background:var(--card);border:1px solid var(--border);color:var(--text);border-radius:8px;height:34px;padding:0 14px;font-size:13px;font-weight:500;cursor:pointer;transition:border-color .15s,background .15s}
.btn:hover{border-color:var(--border2);text-decoration:none}
.btn:disabled{opacity:.5;cursor:default}
.btn.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-ink)}
.btn.primary:hover{filter:brightness(.95)}
.btn.warn{color:var(--red);border-color:color-mix(in srgb,var(--red) 35%,transparent)}
.btn-mini{height:24px;padding:0 9px;font-size:12px;border-radius:6px}
.notice{background:var(--red-soft);border:1px solid color-mix(in srgb,var(--red) 30%,transparent);border-radius:10px;padding:12px 16px;font-size:13.5px;color:var(--red);margin-bottom:20px}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{display:inline-flex;align-items:center;gap:6px;height:30px;padding:0 12px;border-radius:999px;border:1px solid var(--border);background:var(--card);color:var(--text2);font-size:13px}
.chip:hover{border-color:var(--border2);color:var(--text);text-decoration:none}
.chip.on{background:var(--accent);border-color:var(--accent);color:var(--accent-ink)}
.chip .ct{opacity:.75;font-size:12px}
.muted{color:var(--text3)}

/* the big number boxes (founder, 2026-12-17: "i did like the big boxes … where i could read the most
   important numbers off the first screen"): label, a big coloured number, what it counts, why it matters */
.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;margin-bottom:28px}
.kpi{background:var(--card);border:1px solid var(--border);border-radius:16px;padding:20px 22px 18px;box-shadow:var(--shadow);display:flex;flex-direction:column;min-height:168px}
.kpi .k-l{font-size:13px;color:var(--text2);font-weight:500}
.kpi .k-v{font-size:44px;font-weight:650;letter-spacing:-1.2px;line-height:1.05;margin-top:10px;font-variant-numeric:tabular-nums}
.kpi .k-v small{font-size:18px;font-weight:500;letter-spacing:0;color:var(--text3);margin-left:4px}
.kpi .k-s{font-size:13px;color:var(--text2);margin-top:6px;line-height:1.4}
.kpi .k-w{font-size:12px;color:var(--text3);margin-top:auto;padding-top:12px;line-height:1.45;border-top:1px dashed var(--border);margin-top:14px}
.kpi .k-w b{font-weight:600;color:var(--text2)}
.kpi.t-accent .k-v{color:var(--accent)}.kpi.t-green .k-v{color:var(--green)}.kpi.t-yellow .k-v{color:var(--yellow)}
.kpi.t-red .k-v{color:var(--red)}.kpi.t-plain .k-v{color:var(--text)}
.kpi a.k-a{font-size:12.5px;margin-top:6px}
.explain{font-size:13px;color:var(--text3);margin:-4px 0 14px;max-width:760px;line-height:1.5}
@media(max-width:1100px){.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:560px){.kpis{grid-template-columns:1fr}.kpi .k-v{font-size:38px}}

@media(max-width:900px){
  .shell{display:block}
  .side{position:static;width:auto;height:auto;flex-direction:row;flex-wrap:wrap;align-items:center;gap:2px;padding:10px 12px;border-right:0;border-bottom:1px solid var(--border)}
  .side .brand{padding:4px 10px 4px 4px}
  .side .grp{display:none}
  .side a.nv{height:30px;font-size:13px}
  .side a.nv .ct{display:none}
  .side .foot{margin:0 0 0 auto;padding:0}
  .side .foot .who{display:none}
  .topline{padding:10px 16px}
  .content{padding:20px 16px 48px}
  .grid-4,.grid-5{grid-template-columns:repeat(2,minmax(0,1fr))}.grid-3{grid-template-columns:1fr}
  .topline .stamp{display:none}
}
"""

# Applied before first paint so a dark-mode reader never sees a light flash.
THEME_HEAD_JS = """<script>(function(){try{var t=localStorage.getItem('cued-admin-theme');
if(!t)t=matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light';
document.documentElement.setAttribute('data-theme',t);}catch(e){}})();</script>"""

SHELL_JS = """<script>
(function(){
  // theme toggle
  var b=document.getElementById('themeBtn');
  function label(){ if(b) b.textContent = document.documentElement.getAttribute('data-theme')==='dark' ? 'light mode' : 'dark mode'; }
  if(b){ label(); b.addEventListener('click',function(){
    var t=document.documentElement.getAttribute('data-theme')==='dark'?'light':'dark';
    document.documentElement.setAttribute('data-theme',t); try{localStorage.setItem('cued-admin-theme',t);}catch(e){} label(); }); }
  // global person search
  var inp=document.getElementById('gsearch'), res=document.getElementById('gres');
  if(!inp) return;
  var items=[], sel=0, timer=null, last='';
  function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
  function draw(){
    if(!inp.value.trim()){res.classList.remove('on');return;}
    res.innerHTML = items.length ? items.map(function(u,i){
      return '<a href="'+esc(u.url)+'" class="'+(i===sel?'sel':'')+'"><span>'+esc(u.name)+(u.full_name?' <span class="meta">'+esc(u.full_name)+'</span>':'')+'</span><span class="meta">'+esc(u.status)+' · ···'+esc(u.last4)+' · #'+esc(u.id)+'</span></a>';
    }).join('') : '<div class="none">no one matches</div>';
    res.classList.add('on');
  }
  function ask(){
    var q=inp.value.trim(); if(q===last) return; last=q;
    if(!q){items=[];draw();return;}
    fetch('/admin/search?q='+encodeURIComponent(q)).then(function(r){return r.json();}).then(function(d){ if(q!==last) return; items=d.results||[]; sel=0; draw(); }).catch(function(){});
  }
  inp.addEventListener('input',function(){ clearTimeout(timer); timer=setTimeout(ask,120); });
  inp.addEventListener('keydown',function(e){
    if(e.key==='ArrowDown'){sel=Math.min(sel+1,items.length-1);draw();e.preventDefault();}
    else if(e.key==='ArrowUp'){sel=Math.max(sel-1,0);draw();e.preventDefault();}
    else if(e.key==='Enter'&&items[sel]){location.href=items[sel].url;}
    else if(e.key==='Escape'){inp.value='';last='';items=[];draw();inp.blur();}
  });
  inp.addEventListener('blur',function(){ setTimeout(function(){res.classList.remove('on');},150); });
  inp.addEventListener('focus',function(){ if(inp.value.trim()) draw(); });
  document.addEventListener('keydown',function(e){
    var t=e.target; if(e.key==='/' && !(t.tagName==='INPUT'||t.tagName==='TEXTAREA'||t.isContentEditable)){ e.preventDefault(); inp.focus(); }
  });
})();
</script>"""

# Quiet auto-refresh (2026-12-17, founder: "how come it doesnt auto refresh anymore?"). The classic
# dashboard reloaded the whole page every 60s, re-running every query and dropping you back on its first
# tab. This fetches the same URL in the background and swaps only the page body, the stamp and the
# sidebar counts, so scroll stays put. It waits while you type or search, and while the tab is hidden
# (then refreshes as soon as you come back). Pages opt in with page(..., refresh=60).
REFRESH_JS = """<script>
(function(){
  var n = parseInt(document.body.getAttribute('data-refresh') || '0', 10);
  if (!n) return;
  var busy = false, last = Date.now();
  function idle(){
    var a = document.activeElement;
    if (a && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)) return false;
    return !document.querySelector('.search .res.on');
  }
  async function tick(){
    if (busy || document.visibilityState !== 'visible' || !idle()) return;
    busy = true;
    try {
      var r = await fetch(location.href, {cache: 'no-store', credentials: 'same-origin'});
      if (!r.ok) return;
      var doc = new DOMParser().parseFromString(await r.text(), 'text/html');
      var fresh = doc.querySelector('.content'), here = document.querySelector('.content');
      if (fresh && here) here.innerHTML = fresh.innerHTML;
      var st = doc.querySelector('.topline .stamp'), st0 = document.querySelector('.topline .stamp');
      if (st && st0) st0.textContent = st.textContent;
      doc.querySelectorAll('.side a.nv').forEach(function(a){
        var mine = document.querySelector('.side a.nv[href="' + a.getAttribute('href') + '"]');
        if (mine) mine.innerHTML = a.innerHTML;
      });
      last = Date.now();
    } catch (e) { /* offline or signed out: try again next time */ }
    finally { busy = false; }
  }
  setInterval(tick, n * 1000);
  document.addEventListener('visibilitychange', function(){
    if (document.visibilityState === 'visible' && Date.now() - last > n * 1000) tick();
  });
})();
</script>"""

_BALL = ('<svg viewBox="0 0 100 100" aria-hidden="true"><circle cx="50" cy="50" r="48" fill="currentColor"/>'
         '<circle cx="63" cy="61" r="8.6" fill="#fff"/></svg>')

_SEARCH_ICON = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" '
                'aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>')

# (key, label, href, group). Keys are what a page passes as `active`.
NAV = (
    ("home", "Home", "/admin", "People"),
    ("people", "People", "/admin/people", "People"),
    ("messages", "Messages", "/admin/messages", "People"),
    ("meals", "Meals", "/admin/meals", "People"),
    ("waitlist", "Waitlist", "/admin/people?status=waitlist", "People"),
    ("archived", "Archived", "/admin/people?status=archived", "People"),
    ("retention", "Retention", "/admin/retention", "Growth"),
    ("hours", "By hour", "/admin/hours", "Growth"),
    ("adoption", "Adoption", "/admin/adoption", "Growth"),
    ("insights", "Insights", "/admin/insights", "Growth"),
    ("referrals", "Referrals", "/admin/referrals", "Growth"),
    ("system", "System", "/admin/system", "Fix"),
    ("heartbeat", "Heartbeat", "/admin/heartbeat", "Fix"),
    ("consolidation", "Memory jobs", "/admin/consolidation", "Fix"),
    ("costs", "Costs", "/admin/costs", "Money"),
    ("classic", "Classic dashboard", "/admin/classic", "Money"),
    ("team", "Team access", "/admin/team", "Team"),
)


def nav_html(active: str = "", counts: dict | None = None) -> Markup:
    counts = counts or {}
    out = [f'<aside class="side" aria-label="Admin"><a class="brand" href="/admin">{_BALL}cued <small>admin</small></a>']
    group = None
    for key, label, href, grp in NAV:
        if grp != group:
            out.append(f'<div class="grp">{escape(grp)}</div>')
            group = grp
        ct = counts.get(key)
        ct_html = f'<span class="ct">{escape(ct)}</span>' if ct not in (None, "", 0) else ""
        here = " here" if key == active else ""
        aria = ' aria-current="page"' if key == active else ""
        out.append(f'<a class="nv{here}" href="{href}"{aria}><span>{escape(label)}</span>{ct_html}</a>')
    out.append('<div class="foot"><span class="who">all times pacific</span>'
               '<button type="button" class="theme-btn" id="themeBtn">dark mode</button></div></aside>')
    return Markup("".join(out))


def topline_html(stamp: str = "") -> Markup:
    return Markup(
        '<div class="topline"><div class="search">' + _SEARCH_ICON
        + '<input id="gsearch" type="search" placeholder="Find a person by name, number, email or id" '
          'autocomplete="off" aria-label="Find a person"><kbd>/</kbd><div class="res" id="gres" role="listbox"></div></div>'
        + (f'<span class="stamp">{escape(stamp)}</span>' if stamp else "") + '</div>')


def head_html(title: str) -> Markup:
    return Markup(
        '<meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">'
        f'<title>{escape(title)} · cued admin</title>' + THEME_HEAD_JS
        + f'<style>{TOKENS_CSS}{SHELL_CSS}</style>')


def page(title: str, active: str, body: str, *, subtitle: str = "", stamp: str = "",
         counts: dict | None = None, extra_css: str = "", refresh: int = 0) -> str:
    """A complete admin page: head, sidebar, search, then `body` (already-rendered HTML).
    `refresh` = seconds between quiet in-place refreshes (REFRESH_JS); 0 = off."""
    sub = f'<p class="sub">{escape(subtitle)}</p>' if subtitle else '<div style="height:20px"></div>'
    css = f"<style>{extra_css}</style>" if extra_css else ""
    # str(): adding a plain str to a Markup escapes the str, so the pieces join as plain strings
    body_attr = f' data-refresh="{int(refresh)}"' if refresh else ""
    return ("<!DOCTYPE html><html lang=\"en\"><head>" + str(head_html(title)) + css + f"</head><body{body_attr}><div class=\"shell\">"
            + str(nav_html(active, counts)) + '<div class="main">' + str(topline_html(stamp))
            + f'<div class="content"><h1>{escape(title)}</h1>{sub}{body}</div></div></div>' + SHELL_JS + REFRESH_JS + "</body></html>")


def kpi(label: str, value, *, sub: str = "", why: str = "", tone: str = "accent", unit: str = "", link: tuple | None = None) -> str:
    """One big number box. `sub` = what the number counts (may hold trusted HTML from the
    caller); `why` = one line on why it matters. tone: accent | green | yellow | red | plain."""
    u = f"<small>{escape(unit)}</small>" if unit else ""
    a = f'<a class="k-a" href="{escape(link[1])}">{escape(link[0])} →</a>' if link else ""
    return (f'<div class="kpi t-{escape(tone)}"><div class="k-l">{escape(label)}</div>'
            f'<div class="k-v">{escape(value)}{u}</div>'
            + (f'<div class="k-s">{sub}</div>' if sub else "") + a
            + (f'<div class="k-w"><b>Why it matters:</b> {escape(why)}</div>' if why else "") + "</div>")


def explain(text: str) -> str:
    """A one-line plain-English note under a section title."""
    return f'<p class="explain">{escape(text)}</p>'
