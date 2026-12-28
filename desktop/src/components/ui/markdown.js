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

function splitTableRow(line) {
  const trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  const cells = [];
  let current = "";
  for (let i = 0; i < trimmed.length; i += 1) {
    if (trimmed[i] === "\\" && trimmed[i + 1] === "|") {
      current += "|";
      i += 1;
    } else if (trimmed[i] === "|") {
      cells.push(current.trim());
      current = "";
    } else {
      current += trimmed[i];
    }
  }
  cells.push(current.trim());
  return cells;
}

function parseTableSeparator(line) {
  if (!line || !line.includes("|")) return null;
  const cells = splitTableRow(line);
  if (!cells.length || !cells.every((cell) => /^:?-{3,}:?$/.test(cell))) return null;
  return cells.map((cell) => {
    if (cell.startsWith(":") && cell.endsWith(":")) return "center";
    if (cell.endsWith(":")) return "right";
    return "left";
  });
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
      if (listEl) {
        let next = i + 1;
        while (next < lines.length && !lines[next].trim()) next += 1;
        const nextLine = next < lines.length ? lines[next] : "";
        const continues =
          (listTag === "ul" && /^\s*[-*•]\s+/.test(nextLine)) ||
          (listTag === "ol" && /^\s*\d+[.)]\s+/.test(nextLine));
        if (!continues) flushList();
      }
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

    const aligns = line.includes("|") ? parseTableSeparator(lines[i + 1]) : null;
    if (aligns) {
      flushParagraph();
      flushList();
      const headerCells = splitTableRow(line);
      const wrap = document.createElement("div");
      wrap.className = "md-table-wrap";
      const table = document.createElement("table");
      table.className = "md-table";
      const thead = document.createElement("thead");
      const headRow = document.createElement("tr");
      for (let col = 0; col < Math.max(headerCells.length, aligns.length); col += 1) {
        const th = document.createElement("th");
        if (aligns[col]) th.style.textAlign = aligns[col];
        appendInline(th, headerCells[col] || "", openLink);
        headRow.appendChild(th);
      }
      thead.appendChild(headRow);
      table.appendChild(thead);
      i += 2;
      const tbody = document.createElement("tbody");
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        const rowCells = splitTableRow(lines[i]);
        const tr = document.createElement("tr");
        for (let col = 0; col < Math.max(headerCells.length, aligns.length); col += 1) {
          const td = document.createElement("td");
          if (aligns[col]) td.style.textAlign = aligns[col];
          appendInline(td, rowCells[col] || "", openLink);
          tr.appendChild(td);
        }
        tbody.appendChild(tr);
        i += 1;
      }
      table.appendChild(tbody);
      wrap.appendChild(table);
      container.appendChild(wrap);
      continue;
    }

    const quote = /^>\s?(.*)$/.exec(line);
    if (quote) {
      flushParagraph();
      flushList();
      const quoteLines = [];
      while (i < lines.length) {
        const nextQuote = /^>\s?(.*)$/.exec(lines[i]);
        if (!nextQuote) break;
        quoteLines.push(nextQuote[1]);
        i += 1;
      }
      const bq = document.createElement("blockquote");
      bq.className = "md-quote";
      renderMarkdown(bq, quoteLines.join("\n"), { openLink });
      container.appendChild(bq);
      continue;
    }

    const ul = /^\s*[-*•]\s+(.+)$/.exec(line);
    const ol = /^\s*(\d+)[.)]\s+(.+)$/.exec(line);
    if (ul || ol) {
      flushParagraph();
      const nextTag = ul ? "ul" : "ol";
      if (listTag !== nextTag) {
        flushList();
        listEl = document.createElement(nextTag);
        listEl.className = "md-list";
        if (ol && Number(ol[1]) > 1) listEl.start = Number(ol[1]);
        listTag = nextTag;
      }
      const li = document.createElement("li");
      appendInline(li, ul ? ul[1] : ol[2], openLink);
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
