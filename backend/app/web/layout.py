"""HTML rendering for the built-in console.

A server-rendered UI that ships inside the API process. It exists because the Next.js
dashboard needs a Node toolchain, and a QA specialist should be able to open a browser
and review content on any machine that can run the backend — including a locked-down
one with no build tooling.

Deliberately dependency-free: HTML is assembled with f-strings and `html.escape`, and
the entire stylesheet is inlined. No templates to package, no CSS build, nothing to
get out of sync with the API it renders.

Design decisions carried over from the React dashboard so the two agree:

* Status is never encoded by colour alone — every badge carries its label, because
  reviewers print these and roughly 8% of male reviewers have red/green colour vision
  deficiency.
* Evidence excerpts are monospaced, so quoted source text is always distinguishable
  from the engine's own prose.
* Light and dark are one CSS-variable swap, following the OS by default.
"""

from __future__ import annotations

import html
from typing import Iterable, Optional

STATUS_CLASS = {
    "VERIFIED": "ok",
    "FALSE": "bad",
    "UNSUPPORTED": "warn",
    "AMBIGUOUS": "muted",
    "OUTDATED": "orange",
    "NEEDS_HUMAN_REVIEW": "info",
}

SEVERITY_CLASS = {
    "CRITICAL": "bad",
    "HIGH": "orange",
    "MEDIUM": "warn",
    "LOW": "muted",
}

_CSS = """
:root{
  --bg:#ffffff; --fg:#0f172a; --card:#ffffff; --muted:#64748b; --border:#e2e8f0;
  --accent:#0f172a; --accent-fg:#f8fafc; --subtle:#f8fafc;
  --ok:#15803d; --bad:#b91c1c; --warn:#b45309; --orange:#c2410c; --info:#0e7490;
  --radius:10px;
}
@media (prefers-color-scheme: dark){
  :root{
    --bg:#0b1120; --fg:#e2e8f0; --card:#111827; --muted:#94a3b8; --border:#1f2937;
    --accent:#e2e8f0; --accent-fg:#0f172a; --subtle:#0f172a;
    --ok:#4ade80; --bad:#f87171; --warn:#fbbf24; --orange:#fb923c; --info:#38bdf8;
  }
}
html[data-theme="light"]{
  --bg:#ffffff; --fg:#0f172a; --card:#ffffff; --muted:#64748b; --border:#e2e8f0;
  --accent:#0f172a; --accent-fg:#f8fafc; --subtle:#f8fafc;
  --ok:#15803d; --bad:#b91c1c; --warn:#b45309; --orange:#c2410c; --info:#0e7490;
}
html[data-theme="dark"]{
  --bg:#0b1120; --fg:#e2e8f0; --card:#111827; --muted:#94a3b8; --border:#1f2937;
  --accent:#e2e8f0; --accent-fg:#0f172a; --subtle:#0f172a;
  --ok:#4ade80; --bad:#f87171; --warn:#fbbf24; --orange:#fb923c; --info:#38bdf8;
}

*{box-sizing:border-box}
body{
  margin:0; background:var(--bg); color:var(--fg);
  font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  -webkit-font-smoothing:antialiased;
}
a{color:inherit}
.container{max-width:1120px;margin:0 auto;padding:0 24px}

header.top{border-bottom:1px solid var(--border);background:var(--card);position:sticky;top:0;z-index:10}
header.top .container{display:flex;align-items:center;gap:22px;height:56px}
.brand{font-weight:640;display:flex;align-items:center;gap:8px;text-decoration:none}
nav{display:flex;gap:4px;font-size:14px}
nav a{padding:6px 11px;border-radius:7px;color:var(--muted);text-decoration:none}
nav a:hover{color:var(--fg);background:var(--subtle)}
nav a[aria-current="page"]{background:var(--subtle);color:var(--fg);font-weight:540}
.spacer{margin-left:auto}
.env-chip{
  font-size:11px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;
  padding:2px 8px;border-radius:5px;border:1px solid var(--border);
  background:var(--subtle);color:var(--muted);white-space:nowrap;
}

main{padding:32px 0 64px}
h1{font-size:24px;margin:0 0 6px;letter-spacing:-.01em}
h2{font-size:17px;margin:32px 0 12px}
h3{font-size:14px;margin:0 0 8px}
p.sub{color:var(--muted);margin:0 0 24px;font-size:14px}

.card{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);padding:20px;margin-bottom:16px}
.grid{display:grid;gap:16px}
.grid.two{grid-template-columns:1fr 1fr}
@media(max-width:820px){.grid.two{grid-template-columns:1fr}}

label{display:block;font-size:13px;font-weight:560;margin:14px 0 6px}
input,select,textarea{
  width:100%;padding:8px 11px;border:1px solid var(--border);border-radius:8px;
  background:var(--bg);color:var(--fg);font:inherit;font-size:14px;
}
textarea{min-height:220px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;line-height:1.5}
input:focus,select:focus,textarea:focus{outline:2px solid var(--accent);outline-offset:-1px}
button,.btn{
  display:inline-flex;align-items:center;gap:7px;padding:9px 16px;border-radius:8px;
  border:1px solid transparent;background:var(--accent);color:var(--accent-fg);
  font:inherit;font-size:14px;font-weight:540;cursor:pointer;text-decoration:none;
}
button:hover,.btn:hover{opacity:.9}
.btn.ghost{background:transparent;border-color:var(--border);color:var(--fg)}
.btn.sm{padding:5px 11px;font-size:13px}

.badge{
  display:inline-flex;align-items:center;gap:5px;padding:2px 9px;border-radius:999px;
  font-size:11.5px;font-weight:600;border:1px solid currentColor;white-space:nowrap;
}
.ok{color:var(--ok)} .bad{color:var(--bad)} .warn{color:var(--warn)}
.orange{color:var(--orange)} .info{color:var(--info)} .muted{color:var(--muted)}
.badge.ok{background:color-mix(in srgb,var(--ok) 12%,transparent)}
.badge.bad{background:color-mix(in srgb,var(--bad) 12%,transparent)}
.badge.warn{background:color-mix(in srgb,var(--warn) 12%,transparent)}
.badge.orange{background:color-mix(in srgb,var(--orange) 12%,transparent)}
.badge.info{background:color-mix(in srgb,var(--info) 12%,transparent)}
.badge.muted{background:var(--subtle)}

.score{display:flex;gap:26px;align-items:center;flex-wrap:wrap}
.score .num{font-size:46px;font-weight:680;line-height:1;letter-spacing:-.03em}
.score .rec{flex:1;min-width:280px;font-size:14.5px}

.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(112px,1fr));gap:1px;
  background:var(--border);border:1px solid var(--border);border-radius:var(--radius);overflow:hidden;margin-top:20px}
.stats div{background:var(--card);padding:11px 13px}
.stats dt{font-size:10.5px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted)}
.stats dd{margin:3px 0 0;font-size:19px;font-weight:640;font-variant-numeric:tabular-nums}

details.claim{border:1px solid var(--border);border-radius:var(--radius);margin-bottom:10px;background:var(--card)}
details.claim>summary{padding:14px 16px;cursor:pointer;list-style:none;display:flex;gap:10px;align-items:flex-start}
details.claim>summary::-webkit-details-marker{display:none}
details.claim>summary::after{content:"▾";margin-left:auto;color:var(--muted);font-size:12px}
details.claim[open]>summary::after{content:"▴"}
details.claim>summary:hover{background:var(--subtle)}
.claim .body{padding:0 16px 16px;border-top:1px solid var(--border);padding-top:14px}
.claim-text{font-weight:540;margin:6px 0 0;font-size:14.5px}
.loc{font-size:12px;color:var(--muted);margin-top:3px}

.evidence{background:var(--subtle);border-left:3px solid var(--border);padding:10px 13px;border-radius:0 8px 8px 0;margin:8px 0}
.verbatim{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px;line-height:1.6;color:var(--muted)}
.fix{background:color-mix(in srgb,var(--ok) 10%,transparent);border-left:3px solid var(--ok);padding:10px 13px;border-radius:0 8px 8px 0;margin-top:10px;font-size:14px}
.gap{background:color-mix(in srgb,var(--warn) 10%,transparent);border-left:3px solid var(--warn);padding:10px 13px;border-radius:0 8px 8px 0;margin-top:10px;font-size:13.5px}
.note{background:color-mix(in srgb,var(--info) 10%,transparent);border:1px solid color-mix(in srgb,var(--info) 30%,transparent);padding:12px 14px;border-radius:8px;font-size:13.5px;margin-bottom:16px}
.err{background:color-mix(in srgb,var(--bad) 10%,transparent);border:1px solid color-mix(in srgb,var(--bad) 32%,transparent);color:var(--bad);padding:12px 14px;border-radius:8px;font-size:14px;margin-bottom:16px}

table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--border)}
th{font-size:11.5px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);font-weight:600}
tr.row:hover{background:var(--subtle)}
td.num{font-variant-numeric:tabular-nums;font-weight:640}

ul.plain{list-style:none;padding:0;margin:0}
ul.plain li{padding:4px 0;font-size:14px}
.small{font-size:12.5px;color:var(--muted)}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
.empty{border:1px dashed var(--border);border-radius:var(--radius);padding:44px;text-align:center;color:var(--muted)}
footer{border-top:1px solid var(--border);padding:20px 0;color:var(--muted);font-size:12.5px}
.tabs{display:flex;gap:2px;border-bottom:1px solid var(--border);margin:24px 0 18px}
.tabs a{padding:9px 15px;font-size:14px;text-decoration:none;color:var(--muted);border-bottom:2px solid transparent;margin-bottom:-1px}
.tabs a[aria-current="page"]{color:var(--fg);border-bottom-color:var(--accent);font-weight:560}
"""

_THEME_SCRIPT = """
(function(){
  var k='ate-theme', s=localStorage.getItem(k);
  if(s){document.documentElement.setAttribute('data-theme',s);}
  window.__ateToggle=function(){
    var cur=document.documentElement.getAttribute('data-theme');
    var next = cur==='dark' ? 'light' : cur==='light' ? '' : 'dark';
    if(next){document.documentElement.setAttribute('data-theme',next);localStorage.setItem(k,next);}
    else{document.documentElement.removeAttribute('data-theme');localStorage.removeItem(k);}
  };
})();
"""

NAV = [("/", "Dashboard"), ("/reports", "Reports"), ("/clients", "Clients"), ("/console/admin", "Admin")]

#: Held as a constant because f-string expressions cannot contain a backslash before
#: Python 3.12, and inlining the escaped quotes is a portability trap.
CURRENT = ' aria-current="page"'


def esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def badge(text: str, kind: str = "muted") -> str:
    return f'<span class="badge {kind}">{esc(text)}</span>'


def page(
    title: str,
    body: str,
    *,
    active: str = "",
    user_email: Optional[str] = None,
    refresh: Optional[str] = None,
    environment: Optional[str] = None,
) -> str:
    """Wrap body HTML in the full document shell.

    `environment` renders a small chip beside the wordmark. It exists to answer "which
    instance am I looking at", not to warn — the substantive caveat about what a run
    could and could not check belongs on the report itself, where someone about to
    approve content will actually read it, rather than on a page-width banner that
    becomes invisible after the third viewing.
    """
    nav = "".join(
        f'<a href="{esc(href)}"{CURRENT if href == active else ""}>{esc(label)}</a>'
        for href, label in NAV
    )
    # No account controls when there is no account to show. That covers both the
    # sign-in page itself and an open console, where a "Sign out" button would offer
    # to end a session that does not exist.
    account = (
        f'<span class="small">{esc(user_email)}</span>'
        f'<a class="btn ghost sm" href="/console/logout">Sign out</a>'
        if user_email
        else ""
    )
    meta_refresh = f'<meta http-equiv="refresh" content="{esc(refresh)}">' if refresh else ""

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)} · Automotive Truth Engine</title>
{meta_refresh}
<script>{_THEME_SCRIPT}</script>
<style>{_CSS}</style>
</head>
<body>
<header class="top"><div class="container">
  <a class="brand" href="/">&#9878;&#65039; Automotive Truth Engine</a>
  {f'<span class="env-chip" title="Environment posture">{esc(environment)}</span>' if environment else ''}
  <nav>{nav}</nav>
  <span class="spacer"></span>
  <button class="btn ghost sm" onclick="window.__ateToggle()" title="Toggle light / dark / system">&#9680;</button>
  {account}
</div></header>
<main><div class="container">{body}</div></main>
<footer><div class="container">
  Every verdict is grounded in a retrieved trusted-source record. A claim with no
  supporting evidence is never reported as verified.
</div></footer>
</body></html>"""


def stats_grid(pairs: Iterable[tuple[str, object, str]]) -> str:
    cells = "".join(
        f'<div><dt>{esc(label)}</dt><dd class="{kind}">{esc(value)}</dd></div>'
        for label, value, kind in pairs
    )
    return f'<dl class="stats">{cells}</dl>'


def empty(message: str) -> str:
    return f'<div class="empty">{esc(message)}</div>'
