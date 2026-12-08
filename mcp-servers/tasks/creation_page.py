"""What a creation is asked for as, and how it is shown safely. All pure.

What comes back from the model is code we did not write, so `wrap` puts it
behind a policy that loads nothing and sends nothing, and static/creations.html
runs it in a frame with no origin. Both, because either alone is one mistake
from a page that reads somebody's chats.
"""
from __future__ import annotations

import html as html_lib
import json
import re

import light_build

SLIDES, PAGE = "slides", "page"
KINDS = (SLIDES, PAGE)

MAX_HTML = 300_000

_RULES = """You make one finished thing as a single HTML file. Your whole answer
is the file, starting with <!doctype html> and ending with </html>. No
explanation and no code fence.

- Everything is inline. Nothing can be loaded: no CDN, no web fonts, no
  image addresses, no fetch. Draw pictures, icons and charts with inline SVG
  or CSS.
- Plain JavaScript only. No eval, no new Function, no alert, confirm or
  prompt, no links to other sites, no forms that submit.
- localStorage works and is kept for the person. Use it when the thing should
  remember something (a tracker, a checklist).
- Write the real words, in the language they asked in. Never placeholders.
  Do not invent facts about the person or their company: where a number is
  needed and was not given, label it "example".
- Design it well: one clear idea, a strong type scale with system fonts, a
  restrained palette that suits the subject, generous space, good contrast.
  No small label above a title, no purple to blue gradients, no emoji as icons, no em dashes.
"""

_SLIDES = """This is a PRESENTATION.

- Each slide is <section class="slide"> directly in <body>. 6 to 10 slides
  unless they said how many.
- A slide is exactly 1280 by 720 pixels, and everything on it must fit. Set
  type in px: titles 48 or more, body 24 or more. 64px of space at the edges.
- Give each slide one point, and vary the layouts: an opening slide, a big
  number, a comparison, a chart or diagram in SVG, a closing slide. Not a
  title and bullets every time.
- Write no navigation, page numbers or animation. The player adds those.
"""

_PAGE = """This is a page or a small tool (a calculator, tracker, checklist, form,
chart, quiz or report).

- It must really work: every button does something, and bad input is handled.
- It is shown in a frame about 730 pixels wide, and on phones. Keep what it
  does in sight without scrolling where that is possible.
"""


def prompt(kind: str, ask: str, current: str = "", complaint: str = "") -> list[dict]:
    """The messages for a new one, or for a change to `current`."""
    system = _RULES + "\n" + (_SLIDES if kind == SLIDES else _PAGE)
    if current:
        said = ("Here is the file as it is now:\n\n%s\n\nChange it like this: %s\n\n"
                "Keep everything else as it is. Send the whole file."
                % (current, ask.strip()))
    else:
        said = "Make this: %s" % ask.strip()
    if complaint:
        said += ("\n\nYour last answer could not be used: %s. Send the whole file."
                 % complaint)
    return [{"role": "system", "content": system}, {"role": "user", "content": said}]


html_from = light_build.html_from

_SLIDE = re.compile(r"<section\b[^>]*\bclass\s*=\s*[\"'][^\"']*\bslide\b", re.I)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def problem(kind: str, html: str) -> str:
    """Why this cannot be shown, or ""."""
    if not html:
        return "it was not a complete page, so it was probably cut off"
    if len(html) > MAX_HTML:
        return "it was too large"
    if kind == SLIDES and len(_SLIDE.findall(html)) < 2:
        return 'it had no <section class="slide"> slides'
    return ""


def title_in(html: str) -> str:
    found = _TITLE.search(html or "")
    return " ".join(html_lib.unescape(found.group(1)).split())[:80] if found else ""


# --- showing it ------------------------------------------------------------------

_POLICY = ("<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; "
           "script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; "
           "font-src data:; media-src data: blob:; connect-src 'none'; frame-src 'none'; "
           "form-action 'none'; base-uri 'none'\">")

#: A frame with no origin has no localStorage: reading it throws. This one is
#: kept by our page, in the person's own row.
_MEMORY = """<script>(function(){var d=%s;
function send(){parent.postMessage({aiuiCreation:"save",data:d},"*")}
var s={getItem:function(k){return Object.prototype.hasOwnProperty.call(d,k)?d[k]:null},
setItem:function(k,v){d[k]=String(v);send()},removeItem:function(k){delete d[k];send()},
clear:function(){d={};send()},key:function(i){return Object.keys(d)[i]||null},
get length(){return Object.keys(d).length}};
["localStorage","sessionStorage"].forEach(function(n){
try{Object.defineProperty(window,n,{value:s,configurable:true})}catch(e){}})})();</script>"""

_PLAYER = """<style>
html,body{margin:0!important;padding:0!important;width:100%!important;height:100%!important;overflow:hidden!important}
body>section.slide{position:fixed!important;left:0!important;top:0!important;margin:0!important;
width:1280px!important;min-height:720px!important;box-sizing:border-box!important;max-width:none!important;
transform-origin:0 0!important;visibility:hidden!important}
body>section.slide[data-on]{visibility:visible!important}
#aiui-deck{position:fixed;right:4px;bottom:2px;z-index:2147483647;display:flex;align-items:center;gap:4px;
padding:2px;border-radius:8px;background:rgba(10,10,11,.82);color:#ededee;
font:13px/1 -apple-system,"Segoe UI",Roboto,sans-serif;opacity:1;transition:opacity 150ms ease}
#aiui-deck[data-big]{opacity:.15}
#aiui-deck:hover,#aiui-deck:focus-within{opacity:1}
#aiui-deck button{width:32px;height:32px;border:0;border-radius:6px;background:transparent;color:inherit;font:inherit;font-size:18px;cursor:pointer}
#aiui-deck button:hover{background:rgba(255,255,255,.14)}
#aiui-deck button:focus-visible{outline:2px solid #b9c4ff}
#aiui-deck span{min-width:52px;text-align:center;font-variant-numeric:tabular-nums}
</style><script>(function(){
var all=[].slice.call(document.querySelectorAll("section.slide")),at=0;if(!all.length)return;
all.forEach(function(s){if(s.parentNode!==document.body)document.body.appendChild(s)});
var bar=document.createElement("div");bar.id="aiui-deck";
bar.innerHTML='<button type="button" aria-label="Previous slide">&#8249;</button><span aria-live="polite"></span><button type="button" aria-label="Next slide">&#8250;</button>';
document.body.appendChild(bar);var b=bar.querySelectorAll("button"),n=bar.querySelector("span");
function show(i){at=Math.max(0,Math.min(all.length-1,i));
all.forEach(function(s,j){if(j===at){s.setAttribute("data-on","");s.removeAttribute("aria-hidden")}
else{s.removeAttribute("data-on");s.setAttribute("aria-hidden","true")}});
n.textContent=(at+1)+" / "+all.length;fit()}
function fit(){var big=innerHeight>=700,room=innerHeight-(big?0:40),s=all[at],h=Math.max(720,s.scrollHeight),k=Math.min(innerWidth/1280,room/h);
bar.toggleAttribute("data-big",big);
s.style.setProperty("transform","translate("+(innerWidth-1280*k)/2+"px,"+(room-h*k)/2+"px) scale("+k+")","important")}
b[0].onclick=function(){show(at-1)};b[1].onclick=function(){show(at+1)};addEventListener("resize",fit);
addEventListener("keydown",function(e){var k=e.key;
if(k==="ArrowRight"||k==="PageDown"||(k===" "&&e.target.tagName!=="BUTTON")){show(at+1);e.preventDefault()}
else if(k==="ArrowLeft"||k==="PageUp"){show(at-1);e.preventDefault()}
else if(k==="Home")show(0);else if(k==="End")show(all.length-1)});
var x=null;addEventListener("touchstart",function(e){x=e.touches[0].clientX},{passive:true});
addEventListener("touchend",function(e){if(x===null)return;var d=e.changedTouches[0].clientX-x;x=null;
if(Math.abs(d)>40)show(at+(d<0?1:-1))});
show(0)})();</script>"""

_DOCTYPE = re.compile(r"^\s*<!doctype[^>]*>", re.I)


def _in_script(value) -> str:
    """JSON that cannot end the script it sits in."""
    return json.dumps(value).replace("<", "\\u003c")


def wrap(kind: str, html: str, data: dict | None) -> str:
    """The document for the frame: ours first, so nothing in it runs before
    the policy does."""
    body = _DOCTYPE.sub("", html or "", count=1)
    front = "<!doctype html>" + _POLICY + _MEMORY % _in_script(data or {})
    if kind != SLIDES:
        return front + body
    low = body.lower()
    end = low.rfind("</body>")
    if end < 0:
        end = low.rfind("</html>")
    if end < 0:
        end = len(body)
    return front + body[:end] + _PLAYER + body[end:]
