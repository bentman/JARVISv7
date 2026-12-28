// Minimal DOM-only Markdown renderer. Raw HTML is never parsed; it always renders as text.

function safeHttpUrl(raw) {
  try {
    const url = new URL(raw);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return null;
    return url.href;
  } catch {
    return null;
  }
}

function appendInline(parent, text, openLink) {
  const pattern = /(\*\*([^*\n]+)\*\*|__([^_\n]+)__|\*([^*\n]+)\*|`([^`\n]+)`|\[([^\]]+)\]\(([^)\s]+)\))/g;
  let last = 0;
  let match;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) {
      parent.appendChild(document.createTextNode(text.slice(last, match.index)));
    }
    if (match[2] !== undefined || match[3] !== undefined) {
      const strong = document.createElement("strong");
      appendInline(strong, match[2] ?? match[3], openLink);
      parent.appendChild(strong);
    } else if (match[4] !== undefined) {
      const em = document.createElement("em");
      appendInline(em, match[4], openLink);
      parent.appendChild(em);
    } else if (match[5] !== undefined) {
      const code = document.createElement("code");
      code.textContent = match[5];
      parent.appendChild(code);
    } else if (match[6] !== undefined && match[7] !== undefined) {
      const href = safeHttpUrl(match[7]);
      if (href) {
        const link = document.createElement("a");
        link.href = href;
        link.textContent = match[6];
        link.title = href;
        if (openLink) {
          link.addEventListener("click", (event) => {
            event.preventDefault();
            Promise.resolve(openLink(href)).catch(() => undefined);
          });
        }
        parent.appendChild(link);
      } else {
        parent.appendChild(document.createTextNode(match[0]));
      }
    }
    last = pattern.lastIndex;
  }
  if (last < text.length) {
    parent.appendChild(document.createTextNode(text.slice(last)));
  }
}

export function renderMarkdown(container, source, { openLink = null } = {}) {
  const lines = String(source || "").replace(/\r\n?/g, "\n").split("\n");
  let i = 0;
  let paragraph = [];
  let listEl = null;
  let listTag = "";

  const flushParagraph = () => {
    if (!paragraph.length) return;
    const p = document.createElement("p");
    for (let idx = 0; idx < paragraph.length; idx += 1) {
      if (idx > 0) p.appendChild(document.createElement("br"));
      appendInline(p, paragraph[idx], openLink);
    }
    container.appendChild(p);
    paragraph = [];
  };

  const flushList = () => {
    if (listEl) {
      container.appendChild(listEl);
      listEl = null;
      listTag = "";
    }
  };

  while (i < lines.length) {
    const line = lines[i];

    const fence = /^```/.exec(line.trim());
    if (fence) {
      flushParagraph();
      flushList();
      const codeLines = [];
      i += 1;
      while (i < lines.length && !/^```/.test(lines[i].trim())) {
        codeLines.push(lines[i]);
        i += 1;
      }
      const pre = document.createElement("pre");
      pre.className = "md-code";
      const code = document.createElement("code");
      code.textContent = codeLines.join("\n");
      pre.appendChild(code);
      container.appendChild(pre);
      i += 1;
      continue;
    }

    if (!line.trim()) {
      flushParagraph();
      flushList();
      i += 1;
      continue;
    }

    if (/^(\*{3,}|-{3,}|_{3,})\s*$/.test(line.trim())) {
      flushParagraph();
      flushList();
      const hr = document.createElement("hr");
      hr.className = "md-rule";
      container.appendChild(hr);
      i += 1;
      continue;
    }

    const heading = /^(#{1,4})\s+(.+)$/.exec(line.trim());
    if (heading) {
      flushParagraph();
      flushList();
      const level = Math.min(5, heading[1].length + 2);
      const h = document.createElement(`h${level}`);
      h.className = "md-heading";
      appendInline(h, heading[2].trim(), openLink);
      container.appendChild(h);
      i += 1;
      continue;
    }

    const ul = /^\s*[-*•]\s+(.+)$/.exec(line);
    const ol = /^\s*\d+[.)]\s+(.+)$/.exec(line);
    if (ul || ol) {
      flushParagraph();
      const nextTag = ul ? "ul" : "ol";
      if (listTag !== nextTag) {
        flushList();
        listEl = document.createElement(nextTag);
        listEl.className = "md-list";
        listTag = nextTag;
      }
      const li = document.createElement("li");
      appendInline(li, (ul || ol)[1], openLink);
      listEl.appendChild(li);
      i += 1;
      continue;
    }

    flushList();
    paragraph.push(line);
    i += 1;
  }

  flushParagraph();
  flushList();
}
