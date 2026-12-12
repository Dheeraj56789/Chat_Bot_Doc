/**
 * Safe DOM element helpers and XSS-proof Markdown + citation renderer.
 * Never uses innerHTML with untrusted document or model content.
 */

export function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined) continue;
    if (k === "class") {
      node.className = v;
    } else if (k === "text") {
      node.textContent = String(v);
    } else if (k.startsWith("on") && typeof v === "function") {
      node.addEventListener(k.slice(2).toLowerCase(), v);
    } else if (k === "dataset" && typeof v === "object") {
      for (const [dk, dv] of Object.entries(v)) {
        node.dataset[dk] = String(dv);
      }
    } else if (typeof v === "boolean") {
      if (v) node.setAttribute(k, "");
    } else {
      node.setAttribute(k, String(v));
    }
  }
  const list = Array.isArray(children) ? children : [children];
  for (const child of list) {
    if (child === null || child === undefined) continue;
    if (typeof child === "string" || typeof child === "number") {
      node.appendChild(document.createTextNode(String(child)));
    } else {
      node.appendChild(child);
    }
  }
  return node;
}

function appendInlineFormatted(parent, line, citationMap, onCitationClick) {
  // Tokenize inline **bold**, `code`, and [S1] citations safely
  const tokenRegex = /(\*\*[^*]+\*\*|`[^`]+`|\[S\d+\])/g;
  let lastIndex = 0;
  let match;

  while ((match = tokenRegex.exec(line)) !== null) {
    if (match.index > lastIndex) {
      parent.appendChild(document.createTextNode(line.slice(lastIndex, match.index)));
    }
    const token = match[0];
    if (token.startsWith("**") && token.endsWith("**")) {
      parent.appendChild(el("strong", { text: token.slice(2, -2) }));
    } else if (token.startsWith("`") && token.endsWith("`")) {
      parent.appendChild(el("code", { text: token.slice(1, -1) }));
    } else if (/^\[S\d+\]$/.test(token)) {
      const sid = token.slice(1, -1);
      const citation = citationMap.get(sid);
      const chip = el("button", {
        type: "button",
        class: "citation-chip",
        text: sid,
        title: citation ? `${citation.filename} (${citation.source_locator})` : sid,
        onClick: () => {
          if (citation && typeof onCitationClick === "function") {
            onCitationClick(citation);
          }
        },
      });
      parent.appendChild(chip);
    }
    lastIndex = tokenRegex.lastIndex;
  }

  if (lastIndex < line.length) {
    parent.appendChild(document.createTextNode(line.slice(lastIndex)));
  }
}

export function renderSafeMarkdown(container, markdownText, citations = [], onCitationClick = null) {
  container.replaceChildren();
  const citationMap = new Map();
  for (const cit of citations || []) {
    if (cit?.source_id) {
      citationMap.set(cit.source_id, cit);
    }
  }

  const lines = String(markdownText || "").split(/\r?\n/);
  let currentList = null;
  let listType = null;
  let inCodeBlock = false;
  let codeLines = [];

  const flushList = () => {
    if (currentList) {
      container.appendChild(currentList);
      currentList = null;
      listType = null;
    }
  };

  for (const rawLine of lines) {
    if (rawLine.trim().startsWith("```")) {
      flushList();
      if (!inCodeBlock) {
        inCodeBlock = true;
        codeLines = [];
      } else {
        inCodeBlock = false;
        container.appendChild(el("pre", {}, el("code", { text: codeLines.join("\n") })));
      }
      continue;
    }

    if (inCodeBlock) {
      codeLines.push(rawLine);
      continue;
    }

    const line = rawLine.trim();
    if (!line) {
      flushList();
      continue;
    }

    if (line.startsWith("### ")) {
      flushList();
      const h = el("h3");
      appendInlineFormatted(h, line.slice(4), citationMap, onCitationClick);
      container.appendChild(h);
      continue;
    }
    if (line.startsWith("## ")) {
      flushList();
      const h = el("h2");
      appendInlineFormatted(h, line.slice(3), citationMap, onCitationClick);
      container.appendChild(h);
      continue;
    }
    if (line.startsWith("# ")) {
      flushList();
      const h = el("h1");
      appendInlineFormatted(h, line.slice(2), citationMap, onCitationClick);
      container.appendChild(h);
      continue;
    }

    const bulletMatch = /^[-*]\s+(.+)$/.exec(line);
    if (bulletMatch) {
      if (listType !== "ul") {
        flushList();
        listType = "ul";
        currentList = el("ul");
      }
      const li = el("li");
      appendInlineFormatted(li, bulletMatch[1], citationMap, onCitationClick);
      currentList.appendChild(li);
      continue;
    }

    const orderedMatch = /^\d+\.\s+(.+)$/.exec(line);
    if (orderedMatch) {
      if (listType !== "ol") {
        flushList();
        listType = "ol";
        currentList = el("ol");
      }
      const li = el("li");
      appendInlineFormatted(li, orderedMatch[1], citationMap, onCitationClick);
      currentList.appendChild(li);
      continue;
    }

    flushList();
    const p = el("p");
    appendInlineFormatted(p, line, citationMap, onCitationClick);
    container.appendChild(p);
  }

  flushList();
  if (inCodeBlock && codeLines.length) {
    container.appendChild(el("pre", {}, el("code", { text: codeLines.join("\n") })));
  }
}
