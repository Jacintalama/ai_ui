import { getDocument, GlobalWorkerOptions, TextLayer } from "./vendor/pdfjs/build/pdf.min.mjs";

const assets = new URL("./vendor/pdfjs/", import.meta.url);
GlobalWorkerOptions.workerSrc = new URL("build/pdf.worker.min.mjs", assets).href;

// pypdf and PDF.js can split lines and ligatures differently. Keep the mapping
// back to the real text nodes so a match can span several PDF drawing operations.
function normalized(text) {
    return text.normalize("NFKC").replace(/\s+/gu, "");
}

function locateQuote(spans, quote, context) {
    const positions = [];
    const words = [];
    for (const span of spans) {
        const node = span.firstChild;
        if (!node || node.nodeType !== Node.TEXT_NODE) continue;
        let offset = 0;
        for (const character of node.data) {
            const part = normalized(character);
            words.push(part);
            for (let i = 0; i < part.length; i++) {
                positions.push({node, start: offset, end: offset + character.length});
            }
            offset += character.length;
        }
    }
    const pageText = words.join("");
    const needle = normalized(quote);
    if (!needle) return [];
    const at = context.excerpt.indexOf(quote);
    if (at < 0) return [];
    const before = normalized(context.before + context.excerpt.slice(0, at)).slice(-80);
    const after = normalized(context.excerpt.slice(at + quote.length) + (context.after || "")).slice(0, 80);
    let bestScore = -1;
    let bestIndex = -1;
    for (let i = pageText.indexOf(needle); i >= 0; i = pageText.indexOf(needle, i + 1)) {
        let left = 0, right = 0;
        while (left < before.length && pageText[i-left-1] === before[before.length-left-1]) left++;
        while (right < after.length && pageText[i+needle.length+right] === after[right]) right++;
        if (left + right > bestScore) {
            bestIndex = i;
            bestScore = left + right;
        } else if (left + right === bestScore) {
            bestIndex = -1; // An indistinguishable occurrence must not be marked as exact.
        }
    }
    return bestIndex < 0 ? [] : positions.slice(bestIndex, bestIndex + needle.length);
}

function markText(stage, positions) {
    const bounds = stage.getBoundingClientRect();
    for (let i = 0; i < positions.length;) {
        const first = positions[i++];
        let last = first;
        while (i < positions.length && positions[i].node === first.node) last = positions[i++];
        const range = document.createRange();
        range.setStart(first.node, first.start);
        range.setEnd(last.node, last.end);
        for (const rect of range.getClientRects()) {
            if (!rect.width || !rect.height) continue;
            const mark = document.createElement("span");
            mark.dataset.citationHighlight = "";
            Object.assign(mark.style, {
                position: "absolute", background: "rgba(255,199,0,.42)", pointerEvents: "none",
                left: (rect.left - bounds.left) / bounds.width * 100 + "%",
                top: (rect.top - bounds.top) / bounds.height * 100 + "%",
                width: rect.width / bounds.width * 100 + "%", height: rect.height / bounds.height * 100 + "%"
            });
            stage.append(mark);
        }
    }
}

export async function renderCitationPage(host, bytes, pageNumber, quote, context) {
    const wrapper = document.createElement("div");
    host.replaceChildren(wrapper);
    const root = wrapper.attachShadow({mode: "open"});
    const css = document.createElement("link");
    css.rel = "stylesheet";
    css.href = new URL("web/pdf_viewer.css", assets).href;
    const styled = new Promise((resolve, reject) => { css.onload = resolve; css.onerror = reject; });
    root.append(css);
    const stage = document.createElement("div");
    stage.style.cssText = "position:relative;overflow:hidden;background:white;line-height:0";
    root.append(stage);
    const task = getDocument({
        data: bytes, isEvalSupported: false, enableXfa: false, maxImageSize: 16000000,
        cMapUrl: new URL("cmaps/", assets).href, cMapPacked: true,
        standardFontDataUrl: new URL("standard_fonts/", assets).href,
        wasmUrl: new URL("wasm/", assets).href, iccUrl: new URL("iccs/", assets).href
    });
    try {
        const [doc] = await Promise.all([task.promise, styled]);
        if (!host.isConnected) return;
        const page = await doc.getPage(pageNumber);
        const original = page.getViewport({scale: 1});
        const scale = Math.min((host.clientWidth || 640) / original.width, 1400 / original.height, 2);
        const viewport = page.getViewport({scale});
        stage.style.width = viewport.width + "px";
        stage.style.maxWidth = "100%";
        stage.style.setProperty("--total-scale-factor", String(scale * page.userUnit));
        stage.style.setProperty("--scale-round-x", "1px");
        stage.style.setProperty("--scale-round-y", "1px");
        const canvas = document.createElement("canvas");
        canvas.width = Math.ceil(viewport.width);
        canvas.height = Math.ceil(viewport.height);
        canvas.style.cssText = "display:block;width:100%;height:auto";
        canvas.setAttribute("role", "img");
        canvas.setAttribute("aria-label", "Original PDF page " + pageNumber);
        const layer = document.createElement("div");
        layer.className = "textLayer";
        stage.append(canvas, layer);
        const text = new TextLayer({textContentSource: page.streamTextContent(), container: layer, viewport});
        await Promise.all([page.render({canvas, viewport}).promise, text.render()]);
        if (host.isConnected) markText(stage, locateQuote(text.textDivs, quote, context));
        layer.remove();
    } finally {
        await task.destroy();
    }
}
