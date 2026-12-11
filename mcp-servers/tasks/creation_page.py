"""What a creation is asked for as, and how it is shown safely. All pure.

What comes back from the model is code we did not write, so `wrap` puts it
behind a policy that loads nothing and sends nothing, and static/creations.html
runs it in a frame with no origin. Both, because either alone is one mistake
from a page that reads somebody's chats.
"""
from __future__ import annotations

import html as html_lib
import json
import pathlib
import re

import light_build

SLIDES, PAGE = "slides", "page"
DOC, SHEET, DESIGN, DATA, BOARD = "doc", "sheet", "design", "data", "whiteboard"
KINDS = (SLIDES, PAGE, DOC, SHEET, DESIGN, DATA, BOARD)
#: Edited by hand in our own editor (creation_kit/), so these can start empty.
#: The editor shows only the content: whatever else the model wrote is dropped.
EDITED = (DOC, SHEET, BOARD)

MAX_HTML = 300_000

_RULES = """You make one finished thing as a single HTML file. Your whole answer
is the file, starting with <!doctype html> and ending with </html>. No
explanation and no code fence.

- Everything is inline. Nothing can be loaded: no CDN, no web fonts, no
  image addresses, no fetch. Draw pictures, icons and charts with inline SVG
  or CSS. Size each SVG through its own class or attributes,
  never one rule for every svg: that blows a small icon up to the page width.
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
- Write it as the person's own: never name or credit the person who asked,
  and no "made by" or "figures provided by" lines.
"""

_SLIDES = """This is a PRESENTATION.

- Each slide is <section class="slide"> directly in <body>. 6 to 10 slides
  unless they said how many.
- A slide is exactly 1280 by 720 pixels, and everything on it must fit. Set
  type in px: titles 48 or more, body 24 or more. 64px of space at the edges.
- Give each slide one point, and vary the layouts: an opening slide, a big
  number, a comparison, a chart or diagram in SVG, a closing slide. Not a
  title and bullets every time.
- Give every slide its own background. Put decorations (shapes, circles,
  lines) only in empty space, at least 40px from any text: nothing may sit
  on top of text. A decoration that crosses words is removed.
- Write no navigation, page numbers or animation. The player adds those.
- Put all slide content and charts in the HTML, CSS and inline SVG. PowerPoint
  downloads render the slides with the presentation's own JavaScript disabled.
"""

_PAGE = """This is a page or a small tool (a calculator, tracker, checklist, form,
chart, quiz or report).

- It must really work: every button does something, and bad input is handled.
- It is shown in a frame about 730 pixels wide, and on phones. Keep what it
  does in sight without scrolling where that is possible.
"""

_DESIGN = """This is a DESIGN: a poster, flyer, card, logo, banner or a mockup of a
screen. Make one finished composition with a strong point of view, drawn in
HTML, CSS and inline SVG, that looks like a designer made it. It must look
right about 1280 pixels wide and on a phone.
"""

_DATA = """This is a page that SHOWS DATA: a dashboard, report or chart.

- Lead with the one thing the numbers say, then the charts.
- Draw charts in inline SVG from the numbers you were given. Label the axes
  and the values directly. Pick the chart that fits: a line over time, bars to
  compare, never a pie with more than four parts.
- Check every total and percentage against the numbers.
"""

_DOC = """This is a written DOCUMENT. Our editor styles it, so write only this:
<!doctype html><html><head><title>Its name</title></head><body>
<article class="doc"> ... </article></body></html>
Inside: h1 (once, first), h2, h3, p, ul, ol, li, table, blockquote, strong, em.
No style, class, script or SVG. Write it in full, ready to send.
"""

_SHEET = """This is a SPREADSHEET. Our editor draws it, so write only this:
<!doctype html><html><head><title>Its name</title></head><body>
<script type="application/json" id="aiui-data">{"rows": [["Item", "Cost"], ["Rent", "800"], ["Total", "=SUM(B2:B2)"]]}</script>
</body></html>
Valid JSON. Every cell is a string. The first row is the headings. At most 26
columns and 200 rows. A cell that can be worked out is a formula: + - * / ^,
brackets, comparisons, A1 and A1:B9 references, and SUM, AVERAGE, MIN, MAX,
COUNT, COUNTA, ROUND, ABS, IF, SUMIF, COUNTIF. Nothing else is understood.
"""

_BOARD = """This is a WHITEBOARD, 1600 wide by 900 high. Our editor draws it, so write
only this:
<!doctype html><html><head><title>Its name</title></head><body>
<script type="application/json" id="aiui-data">{"items": [
{"id": "a", "type": "note", "x": 100, "y": 100, "w": 200, "h": 140, "text": "Idea", "color": "yellow"},
{"id": "b", "type": "box", "x": 500, "y": 100, "w": 220, "h": 100, "text": "Step", "color": "blue"},
{"id": "c", "type": "arrow", "from": "a", "to": "b", "color": "gray"}]}</script>
</body></html>
Valid JSON. Types: note, box, circle, text (each with x, y, w, h, text) and arrow
(from and to are ids). Colors: yellow, blue, green, pink, gray. Text is 22
pixels, so make a shape big enough for its words. Nothing overlaps, everything
is inside the board, and it is laid out neatly with room between things.
"""

_KINDS = {SLIDES: _SLIDES, DOC: _DOC, SHEET: _SHEET, DESIGN: _DESIGN, DATA: _DATA,
          BOARD: _BOARD}


def prompt(kind: str, ask: str, current: str = "", complaint: str = "") -> list[dict]:
    """The messages for a new one, or for a change to `current`."""
    system = _RULES + "\n" + _KINDS.get(kind, _PAGE)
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


_EM = re.compile(r"\s*(?:\u2014|&mdash;|&#8212;)\s*")
_EN = re.compile(r"(\s*)(?:\u2013|&ndash;|&#8211;)(\s*)")


def html_from(text: str) -> str:
    """The page in an answer, with no long dashes: the prompt forbids them
    and the model still wrote them (live, 2026-12-10 and 11)."""
    html = light_build.html_from(text)
    html = _EM.sub(", ", html)
    return _EN.sub(lambda m: " - " if m.group(1) or m.group(2) else "-", html)

_SLIDE = re.compile(r"<section\b[^>]*\bclass\s*=\s*[\"'][^\"']*\bslide\b", re.I)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def problem(kind: str, html: str, *, generated: bool = False) -> str:
    """Why this cannot be shown, or ""."""
    if not html:
        return "it was not a complete page, so it was probably cut off"
    if len(html) > MAX_HTML:
        return "it was too large"
    if kind == SLIDES and len(_SLIDE.findall(html)) < 2:
        return 'it had no <section class="slide"> slides'
    if kind in EDITED:
        content = _content(kind, html)
        if not content:
            return ('it had no <article class="doc">' if kind == DOC else
                    'it had no valid JSON in <script type="application/json" id="aiui-data">')
        if generated and kind == SHEET and not any(
            cell is not None and str(cell).strip() for row in json.loads(content)["rows"] for cell in row
        ):
            return "the sheet had no data; fill in the headers and rows requested"
    return ""


# --- what is edited by hand --------------------------------------------------------

_ARTICLE = re.compile(r"<article\b[^>]*>(.*)</article>", re.I | re.S)
_JSON = re.compile(r"<script\b[^>]*\bid\s*=\s*[\"']aiui-data[\"'][^>]*>(.*?)</script>", re.I | re.S)
_LIST_IN = {SHEET: "rows", BOARD: "items"}
_EMPTY = {DOC: "<h1>Untitled</h1><p><br></p>", SHEET: '{"rows": [[""]]}', BOARD: '{"items": []}'}
#: Our editor's name for what was typed into version n (creation_kit/edits.js).
EDIT_KEY = "aiui-edit:%d"


def _good_json(kind: str, said: str) -> str:
    """The same JSON made plain, or "" for what the editor could not open."""
    key = _LIST_IN[kind]
    try:
        data = json.loads(said)
        rows = data[key]
    except (ValueError, KeyError, TypeError, RecursionError):
        return ""
    if not isinstance(rows, list) or not all(
            isinstance(r, list if kind == SHEET else dict) for r in rows):
        return ""
    kept = {key: rows}
    if kind == SHEET:
        for name, limit in (("rowCount", 1000), ("columnCount", 26)):
            count = data.get(name)
            if type(count) is int and 1 <= count <= limit:
                kept[name] = count
    return _in_script(kept)


def _content(kind: str, html: str) -> str:
    """What a doc, sheet or board says, without the page around it, or ""."""
    if kind == DOC:
        found = _ARTICLE.search(html or "")
        return found.group(1).strip() if found else ""
    found = _JSON.search(html or "")
    content = _good_json(kind, found.group(1)) if found else ""
    if content or kind != SHEET or "<table" not in (html or "").lower():
        return content
    # Some existing sheets were generated as a plain HTML table.
    from lxml import html as markup
    tree = markup.document_fromstring(html)
    markup.etree.strip_elements(tree, "style", "script", "template", with_tail=False)
    tables = tree.xpath("//table")
    if not tables:
        return ""
    rows = []
    for tr in tables[0].xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr"):
        cells = [" ".join("".join(td.itertext()).split()) for td in tr.xpath("./th|./td")]
        if cells:
            rows.append(cells)
    if not rows or len(rows) > 1000 or any(len(row) > 26 for row in rows):
        return ""
    return _in_script({"rows": rows})


def _page_of(kind: str, title: str, content: str) -> str:
    inside = ('<article class="doc">%s</article>' if kind == DOC else
              '<script type="application/json" id="aiui-data">%s</script>') % content
    return ("<!doctype html><html><head><title>%s</title></head><body>%s</body></html>"
            % (html_lib.escape(title), inside))


def blank(kind: str) -> str:
    return _page_of(kind, "Untitled", _EMPTY[kind])


def with_edits(kind: str, html: str, n: int, data: dict | None) -> str:
    """Version n as it looks to the person, with what they typed into it."""
    typed = (data or {}).get(EDIT_KEY % n)
    if kind not in EDITED or not isinstance(typed, str):
        return html
    if kind != DOC:
        typed = _good_json(kind, typed)
    return _page_of(kind, title_in(html), typed) if typed else html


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

_PLAYER_STYLE = """<style>
html,body{margin:0!important;padding:0!important;width:100%!important;height:100%!important;overflow:hidden!important}
body>section.slide{position:fixed!important;left:0!important;top:0!important;margin:0!important;
width:1280px!important;min-height:720px!important;box-sizing:border-box!important;max-width:none!important;
transform-origin:0 0!important;visibility:hidden!important;box-shadow:0 10px 50px rgba(0,0,0,.45)!important}
body>section.slide[data-on]{visibility:visible!important}
#aiui-deck{position:fixed;left:50%;bottom:8px;transform:translateX(-50%);z-index:2147483647;display:flex;align-items:center;gap:4px;
padding:2px;border-radius:8px;background:rgba(10,10,11,.82);color:#ededee;
font:13px/1 -apple-system,"Segoe UI",Roboto,sans-serif;opacity:1;transition:opacity 300ms ease}
#aiui-deck[data-quiet]{opacity:.5}
#aiui-deck:hover,#aiui-deck:focus-within{opacity:1}
#aiui-deck button{width:32px;height:32px;border:0;border-radius:6px;background:transparent;color:inherit;font:inherit;font-size:18px;cursor:pointer}
#aiui-deck button:hover{background:rgba(255,255,255,.14)}
#aiui-deck button:focus-visible{outline:2px solid #b9c4ff}
#aiui-deck span{min-width:52px;text-align:center;font-variant-numeric:tabular-nums}
</style>"""
PLAYER_SCRIPT = """(function(){
var all=[].slice.call(document.querySelectorAll("section.slide")),at=0;if(!all.length)return;
all.forEach(function(s){if(s.parentNode!==document.body)document.body.appendChild(s)});
var bar=document.createElement("div");bar.id="aiui-deck";
bar.innerHTML='<button type="button" aria-label="Previous slide">&#8249;</button><span aria-live="polite"></span><button type="button" aria-label="Next slide">&#8250;</button>';
document.body.appendChild(bar);var b=bar.querySelectorAll("button"),n=bar.querySelector("span");
function show(i){at=Math.max(0,Math.min(all.length-1,i));
all.forEach(function(s,j){if(j===at){s.setAttribute("data-on","");s.removeAttribute("aria-hidden")}
else{s.removeAttribute("data-on");s.setAttribute("aria-hidden","true")}});
n.textContent=(at+1)+" / "+all.length;edge(all[at]);fit()}
function edge(s){var c=getComputedStyle(s).backgroundColor,r=document.documentElement.style,d=document.body.style,
a=c.slice(c.indexOf("(")+1,c.length-1).split(","),v;
if(c==="transparent"||(c.indexOf("rgb")===0&&a.length===4&&parseFloat(a[3])===0)){r.removeProperty("background");d.removeProperty("background");return}
v=c.indexOf("rgb")===0?"rgb("+[0,1,2].map(function(i){return Math.round(parseFloat(a[i])*.6)}).join(", ")+")"
:"color-mix(in srgb, "+c+" 60%, #000)";
r.setProperty("background",v,"important");d.setProperty("background",v,"important")}
function words(s){var w=document.createTreeWalker(s,NodeFilter.SHOW_TEXT),out=[],t,g;
while((t=w.nextNode())){if(!t.nodeValue.trim())continue;g=document.createRange();g.selectNodeContents(t);
[].forEach.call(g.getClientRects(),function(q){var k=q.height*.18;
if(q.width&&q.height)out.push({left:q.left,right:q.right,top:q.top+k,bottom:q.bottom-k})})}return out}
function round(e,q){var r=getComputedStyle(e).borderTopLeftRadius,n=parseFloat(r)||0;
return r.slice(-1)==="%"?n>=40:n>=.4*Math.min(q.width,q.height)}
function crosses(q,o,t){var inBox=function(x,y){if(!o)return x>=q.left-1&&x<=q.right+1&&y>=q.top-1&&y<=q.bottom+1;
var a=(x-(q.left+q.right)/2)/(q.width/2),b=(y-(q.top+q.bottom)/2)/(q.height/2);return a*a+b*b<=1.02},
cx=(q.left+q.right)/2,cy=(q.top+q.bottom)/2,
px=Math.max(t.left,Math.min(cx,t.right)),py=Math.max(t.top,Math.min(cy,t.bottom)),hit;
if(o){var a=(px-cx)/(q.width/2),b=(py-cy)/(q.height/2);hit=a*a+b*b<1}
else hit=q.left<t.right&&t.left<q.right&&q.top<t.bottom&&t.top<q.bottom;
return hit&&!(inBox(t.left,t.top)&&inBox(t.right,t.top)&&inBox(t.left,t.bottom)&&inBox(t.right,t.bottom))}
function clear(s){var box=s.getBoundingClientRect(),ws=words(s);
[].forEach.call(s.querySelectorAll("*"),function(e){var st=getComputedStyle(e),q,o;
if(st.position!=="absolute"&&st.position!=="fixed")return;
if(e.textContent.trim()||e.querySelector("img,video,canvas,picture")||/^(IMG|VIDEO|CANVAS|PICTURE)$/.test(e.tagName))return;
q=e.getBoundingClientRect();if(!q.width||!q.height||q.width*q.height>.6*box.width*box.height)return;
o=round(e,q);if(ws.some(function(t){return crosses(q,o,t)}))e.style.setProperty("visibility","hidden","important")})}
function fit(){var big=innerHeight>=700,room=innerHeight-(big?0:40),s=all[at],h=Math.max(720,s.scrollHeight),k=Math.min(innerWidth/1280,room/h);
bar.toggleAttribute("data-big",big);
s.style.setProperty("transform","translate("+(innerWidth-1280*k)/2+"px,"+(room-h*k)/2+"px) scale("+k+")","important")}
b[0].onclick=function(){show(at-1)};b[1].onclick=function(){show(at+1)};addEventListener("resize",fit);
var tq=0;function wake(){bar.removeAttribute("data-quiet");clearTimeout(tq);
tq=setTimeout(function(){if(innerHeight>=700)bar.setAttribute("data-quiet","")},3000)}
["mousemove","keydown","touchstart"].forEach(function(t){addEventListener(t,wake,{passive:true})});wake();
addEventListener("click",function(e){if(e.target.closest&&e.target.closest("a,button,input,select,textarea,label,summary,[onclick],[contenteditable],#aiui-deck"))return;
if(String(getSelection()))return;show(at+(e.clientX<innerWidth/3?-1:1))});
addEventListener("keydown",function(e){var k=e.key;
if(k==="ArrowRight"||k==="PageDown"||(k===" "&&e.target.tagName!=="BUTTON")){show(at+1);e.preventDefault()}
else if(k==="ArrowLeft"||k==="PageUp"){show(at-1);e.preventDefault()}
else if(k==="Home")show(0);else if(k==="End")show(all.length-1)});
var x=null;addEventListener("touchstart",function(e){x=e.touches[0].clientX},{passive:true});
addEventListener("touchend",function(e){if(x===null)return;var d=e.changedTouches[0].clientX-x;x=null;
if(Math.abs(d)>40)show(at+(d<0?1:-1))});
all.forEach(clear);show(0);return show})();"""
_PLAYER = _PLAYER_STYLE + "<script>" + PLAYER_SCRIPT + "</script>"

#: A design (a poster, a card) is one composition and is seen whole. In a
#: frame narrower than a desktop (the chat shows it about 736 wide) it is laid
#: out at 1024 and scaled down to fit, as a slide is; at that width it would
#: otherwise reflow into a tall column cut off by the frame. On a phone it
#: keeps its own layout, and anything that would shrink below 0.4 scrolls.
_FIT = """<script>(function(){var d=document.documentElement,b=document.body;if(!b)return;
var P=["width","transform","transform-origin","flex-shrink"];
function fit(){P.forEach(function(p){b.style.removeProperty(p)});d.style.removeProperty("overflow");
var vw=innerWidth,vh=innerHeight;if(vw<600)return;
var w=Math.max(vw,1024),st=getComputedStyle(b),m=parseFloat(st.marginLeft)+parseFloat(st.marginRight);
b.style.setProperty("width",(w-m)+"px","important");
var h=d.scrollHeight,k=Math.min(vw/w,vh/h,1);
if(k>=1||k<.4){if(k<.4||w===vw)b.style.removeProperty("width");return}
b.style.setProperty("transform-origin","0 0","important");
b.style.setProperty("transform","translate("+(vw-w*k)/2+"px,"+Math.max(0,(vh-h*k)/2)+"px) scale("+k+")","important");
d.style.setProperty("overflow","hidden","important")}
var t;addEventListener("resize",function(){clearTimeout(t);t=setTimeout(fit,60)});
addEventListener("load",fit);fit();setTimeout(fit,400)})();</script>"""

_KIT = pathlib.Path(__file__).parent / "creation_kit"


def _kit(kind: str) -> str:
    return (_KIT / "edits.html").read_text(encoding="utf8") + (
        _KIT / (kind + ".html")).read_text(encoding="utf8")


_DOCTYPE = re.compile(r"^\s*<!doctype[^>]*>", re.I)


def _in_script(value) -> str:
    """JSON that cannot end the script it sits in."""
    return json.dumps(value).replace("<", "\\u003c")


def wrap(kind: str, html: str, data: dict | None, n: int = 1) -> str:
    """The document for the frame: ours first, so nothing in it runs before
    the policy does."""
    body = _DOCTYPE.sub("", html or "", count=1)
    front = "<!doctype html>" + _POLICY + _MEMORY % _in_script(data or {})
    if kind in EDITED:
        return (front + "<script>var AIUI_KEY=%s</script>" % json.dumps(EDIT_KEY % n)
                + _page_of(kind, title_in(html), _content(kind, html) or _EMPTY[kind])
                + _kit(kind))
    tail = {SLIDES: _PLAYER, DESIGN: _FIT}.get(kind)
    if not tail:
        return front + body
    low = body.lower()
    end = low.rfind("</body>")
    if end < 0:
        end = low.rfind("</html>")
    if end < 0:
        end = len(body)
    return front + body[:end] + tail + body[end:]
