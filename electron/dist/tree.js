"use strict";
(() => {
    if (window.__lx)
        return "already-installed";
    const INTERACTIVE = new Set(["button", "link", "textbox", "searchbox", "checkbox", "radio",
        "combobox", "listbox", "option", "slider", "spinbutton", "switch", "menuitem",
        "menuitemcheckbox", "menuitemradio", "tab", "treeitem"]);
    const LANDMARK = new Set(["navigation", "main", "banner", "contentinfo", "complementary",
        "region", "form", "search"]);
    const TEXT_LEAF = new Set(["P", "LI", "TD", "TH", "PRE", "BLOCKQUOTE", "FIGCAPTION",
        "CAPTION", "DD", "DT", "H1", "H2", "H3", "H4", "H5", "H6"]);
    const SKIP_TAG = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "HEAD", "META",
        "LINK", "TITLE", "BASE", "SVG", "PATH"]);
    const DATA_STATES = new Set(["open", "closed", "checked", "unchecked", "indeterminate", "active",
        "inactive", "on", "off", "selected", "unselected", "expanded", "collapsed", "disabled"]);
    const NAME_MAX = 120;
    const WALK_NODE_CAP = 30000;
    const FOLD_LINK_LIMIT = 8;
    const FROM_CONTENT = new Set(["button", "link", "heading", "option", "menuitem",
        "menuitemcheckbox", "menuitemradio", "tab", "treeitem", "cell", "columnheader",
        "rowheader", "listitem", "checkbox", "radio", "switch"]);
    const refs = new Map();
    const elRefs = new Map();
    let refSeq = 0;
    let generation = 0;
    const docId = Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
    const clean = (s, max) => {
        s = (s || "").replace(/\s+/g, " ").trim();
        return s.length > max ? s.slice(0, max) + "…" : s;
    };
    const SECRET_AUTOCOMPLETE = /(^|\s)(current-password|new-password|one-time-code|cc-number|cc-csc)(\s|$)/;
    const seenSecret = new WeakSet();
    function isSecret(el) {
        if (!el || el.tagName !== "INPUT")
            return false;
        if (seenSecret.has(el))
            return true;
        const t = (el.type || "").toLowerCase();
        const ac = (el.getAttribute("autocomplete") || "").toLowerCase();
        if (t === "password" || SECRET_AUTOCOMPLETE.test(ac)) {
            seenSecret.add(el);
            return true;
        }
        return false;
    }
    function roleOf(el) {
        const explicit = (el.getAttribute("role") || "").trim().split(/\s+/)[0];
        if (explicit)
            return explicit;
        const tag = el.tagName;
        if (tag === "A")
            return el.hasAttribute("href") ? "link" : "generic";
        if (tag === "BUTTON")
            return "button";
        if (tag === "SUMMARY")
            return "button";
        if (tag === "SELECT")
            return el.multiple || el.size > 1 ? "listbox" : "combobox";
        if (tag === "TEXTAREA")
            return "textbox";
        if (tag === "IMG")
            return (el.getAttribute("alt") === "" ? "presentation" : "img");
        if (tag === "INPUT") {
            const t = (el.type || "text").toLowerCase();
            if (t === "hidden")
                return "hidden";
            if (t === "submit" || t === "button" || t === "reset" || t === "image")
                return "button";
            if (t === "checkbox")
                return "checkbox";
            if (t === "radio")
                return "radio";
            if (t === "range")
                return "slider";
            if (t === "number")
                return "spinbutton";
            if (t === "search")
                return "searchbox";
            return "textbox";
        }
        if (/^H[1-6]$/.test(tag))
            return "heading";
        if (tag === "NAV")
            return "navigation";
        if (tag === "MAIN")
            return "main";
        if (tag === "HEADER")
            return "banner";
        if (tag === "FOOTER")
            return "contentinfo";
        if (tag === "ASIDE")
            return "complementary";
        if (tag === "FORM")
            return "form";
        if (tag === "SECTION")
            return (el.getAttribute("aria-label") || el.getAttribute("aria-labelledby")) ? "region" : "generic";
        if (tag === "ARTICLE")
            return "article";
        if (tag === "DIALOG")
            return "dialog";
        if (tag === "UL" || tag === "OL")
            return "list";
        if (tag === "LI")
            return "listitem";
        if (tag === "TABLE")
            return "table";
        if (tag === "TR")
            return "row";
        if (tag === "TD")
            return "cell";
        if (tag === "TH")
            return "columnheader";
        if (tag === "OPTION")
            return "option";
        if (tag === "DETAILS")
            return "group";
        if (el.isContentEditable && !(el.parentElement && el.parentElement.isContentEditable))
            return "textbox";
        if (el.hasAttribute("onclick"))
            return "button";
        return "generic";
    }
    const EDITABLE_SEL = "input:not([type=hidden]),textarea,select,[contenteditable=''],[contenteditable='true']";
    function orphanLabelFor(el) {
        let a = el.parentElement;
        for (let i = 0; a && a !== document.body && i < 8; i++, a = a.parentElement) {
            const labels = Array.from(a.querySelectorAll("label")).filter(l => {
                if (l.contains(el))
                    return false;
                const target = l.htmlFor ? document.getElementById(l.htmlFor) : null;
                return !target || target.contains(el);
            });
            if (!labels.length)
                continue;
            if (labels.length !== 1)
                return "";
            for (const c of a.querySelectorAll(EDITABLE_SEL)) {
                if (c === el || el.contains(c) || c.contains(el))
                    continue;
                if (visible(c))
                    return "";
            }
            return labels[0].textContent || "";
        }
        return "";
    }
    const CONTROL_TEXT_TAGS = new Set(["SELECT", "OPTION", "TEXTAREA", "SCRIPT", "STYLE", "TEMPLATE"]);
    function plainText(node) {
        let out = "";
        const walk = (n) => {
            if (n.nodeType === 3) {
                out += n.textContent;
                return;
            }
            if (n.nodeType !== 1 || CONTROL_TEXT_TAGS.has(n.tagName))
                return;
            for (const c of n.childNodes)
                walk(c);
            if (n.tagName === "TD" || n.tagName === "TH" || n.tagName === "BR")
                out += " ";
        };
        walk(node);
        return out.replace(/\s+/g, " ").trim();
    }
    const TABLE_ROW_CAP = 200;
    const HAS_WORD = /[\p{L}\p{N}]/u;
    const AMOUNT = /^[\d,.\s]+$/;
    const DITTO = /^(〃|″|”|"|同上)$/;
    function hasControl(cell) {
        return !!cell.querySelector("input:not([type=hidden]),select,textarea");
    }
    function tableGrid(table) {
        const rows = Array.from(table.rows).filter(tr => tr.closest("table") === table);
        if (rows.length > TABLE_ROW_CAP)
            return null;
        const grid = [], pos = new Map();
        rows.forEach((tr, r) => {
            grid[r] = grid[r] || [];
            let c = 0;
            for (const cell of tr.cells) {
                while (grid[r][c])
                    c++;
                pos.set(cell, { r, c });
                const rs = Math.max(1, Math.min(cell.rowSpan || 1, rows.length - r));
                const cs = Math.max(1, Math.min(cell.colSpan || 1, 50));
                for (let i = 0; i < rs; i++)
                    for (let j = 0; j < cs; j++)
                        (grid[r + i] = grid[r + i] || [])[c + j] = cell;
                c += cs;
            }
        });
        return { grid, pos, rows };
    }
    function headerLike(tr, cells) {
        if (tr.parentElement && tr.parentElement.tagName === "THEAD")
            return true;
        const own = Array.from(tr.cells);
        if (own.length && own.every(c => c.tagName === "TH"))
            return true;
        if (cells.some(hasControl))
            return false;
        const texts = own.map(plainText).filter(Boolean);
        return texts.length > 0 && !texts.some(t => AMOUNT.test(t) && /\d/.test(t));
    }
    function usableLabel(t) {
        return !!t && HAS_WORD.test(t) && !(AMOUNT.test(t) && t.replace(/\D/g, "").length > 3) && t.length <= 40;
    }
    function textBefore(cell, el) {
        let out = "", done = false;
        const walk = (n) => {
            if (done)
                return;
            if (n === el) {
                done = true;
                return;
            }
            if (n.nodeType === 3) {
                out += n.textContent;
                return;
            }
            if (n.nodeType !== 1 || CONTROL_TEXT_TAGS.has(n.tagName))
                return;
            for (const c of n.childNodes)
                walk(c);
        };
        walk(cell);
        return out.replace(/\s+/g, " ").trim();
    }
    function tableContextName(el) {
        const cell = el.closest("td,th");
        const table = cell && cell.closest("table");
        if (!table)
            return "";
        return tableNames(table).get(el) || "";
    }
    let domVersion = 0, domWatched = false;
    try {
        new MutationObserver(() => { domVersion++; }).observe(document, {
            subtree: true, childList: true, characterData: true, attributes: true,
            attributeFilter: ["aria-label", "aria-labelledby", "placeholder", "title", "rowspan",
                "colspan", "type", "for", "id", "role"]
        });
        domWatched = true;
    }
    catch (e) { }
    const tableNameCache = new WeakMap();
    function tableNames(table) {
        const hit = tableNameCache.get(table);
        if (domWatched && hit && hit.v === domVersion)
            return hit.names;
        const names = computeTableNames(table);
        tableNameCache.set(table, { v: domVersion, names });
        return names;
    }
    function computeTableNames(table) {
        const out = new Map();
        const g = tableGrid(table);
        if (!g)
            return out;
        const items = [];
        for (const el of table.querySelectorAll(FORM_CONTROL_SEL)) {
            if (el.closest("table") !== table || hasOwnName(el))
                continue;
            const cell = el.closest("td,th");
            if (!cell || !g.pos.has(cell))
                continue;
            const { r, c } = g.pos.get(cell);
            const p = contextParts(el, cell, table, g);
            items.push({ el, r, c, kind: controlKind(el), base: p.name, hasCol: p.hasCol, row: "", col: "" });
        }
        const cols = new Set(items.map(it => it.c));
        const named = items.some(it => it.base);
        for (const it of items) {
            if (!it.hasCol && cols.size > 1)
                it.col = "第" + (it.c + 1) + "列";
            if (!it.base && it.col && named)
                it.row = "第" + (it.r + 1) + "行";
        }
        const full = (it) => [it.base, it.row, it.col].filter(Boolean).join(" · ");
        const groups = new Map();
        for (const it of items) {
            if (!full(it))
                continue;
            const k = it.kind + "\u0000" + it.r + "\u0000" + full(it);
            if (!groups.has(k))
                groups.set(k, []);
            groups.get(k).push(it);
        }
        for (const list of groups.values()) {
            if (list.length > 1)
                list.forEach((it, i) => { it.col = [it.col, "第" + (i + 1) + "格"].filter(Boolean).join(" · "); });
        }
        const byName = new Map();
        for (const it of items) {
            if (!full(it))
                continue;
            const k = it.kind + "\u0000" + full(it);
            if (!byName.has(k))
                byName.set(k, []);
            byName.get(k).push(it);
        }
        for (const list of byName.values()) {
            if (list.length > 1 && new Set(list.map(it => it.r)).size > 1)
                list.forEach(it => { if (!it.row)
                    it.row = "第" + (it.r + 1) + "行"; });
        }
        for (const it of items) {
            const name = full(it);
            if (name)
                out.set(it.el, name);
        }
        return out;
    }
    const FORM_CONTROL_SEL = "input:not([type=hidden]),select,textarea";
    function controlKind(el) {
        if (el.tagName !== "INPUT")
            return el.tagName;
        const t = (el.type || "text").toLowerCase();
        return t === "checkbox" || t === "radio" ? t : "text";
    }
    function hasOwnName(el) {
        if (el.getAttribute("aria-label") || el.getAttribute("aria-labelledby"))
            return true;
        if (el.labels && Array.from(el.labels).some(l => plainText(l)))
            return true;
        return !!(el.getAttribute("placeholder") || el.title);
    }
    function contextParts(el, cell, table, g) {
        const { r, c } = g.pos.get(cell);
        const parts = [];
        const outerCell = table.parentElement && table.parentElement.closest("td,th");
        if (outerCell && outerCell.parentElement) {
            const first = outerCell.parentElement.cells[0];
            if (first && first !== outerCell && !first.contains(table)) {
                const t = plainText(first);
                if (t && t.length <= 6 && HAS_WORD.test(t))
                    parts.push(t);
            }
        }
        let rowLabel = "";
        const before = textBefore(cell, el);
        if (usableLabel(before))
            rowLabel = before + "（填空）";
        for (let cc = c - 1; !rowLabel && cc >= 0; cc--) {
            const left = g.grid[r][cc];
            if (!left || left === cell)
                continue;
            const t = plainText(left);
            if (DITTO.test(t)) {
                for (let rr = r - 1; rr >= 0 && !rowLabel; rr--) {
                    const up = g.grid[rr] && g.grid[rr][cc];
                    const ut = up ? plainText(up) : "";
                    if (usableLabel(ut))
                        rowLabel = ut;
                    else if (!DITTO.test(ut))
                        break;
                }
                break;
            }
            if (usableLabel(t))
                rowLabel = t;
        }
        let colLabel = "", headerRow = -1;
        for (let rr = r - 1; rr >= 0; rr--) {
            const rowCells = (g.grid[rr] || []).filter(Boolean);
            if (!headerLike(g.rows[rr], rowCells))
                continue;
            const h = g.grid[rr][c];
            const t = h ? plainText(h) : "";
            if (!t || !HAS_WORD.test(t))
                break;
            colLabel = t;
            headerRow = rr;
            const texts = (g.grid[rr] || []).map(x => (x ? plainText(x) : ""));
            const sameHeads = new Set((g.grid[rr] || []).filter(x => x && plainText(x) === t));
            if (sameHeads.size > 1) {
                for (let cc = c - 1; cc >= 0; cc--) {
                    const p = texts[cc];
                    if (p && p !== t) {
                        colLabel = p + " " + t;
                        break;
                    }
                }
            }
            break;
        }
        if (!rowLabel && colLabel) {
            let n = 0, total = 0;
            for (let rr = headerRow + 1; rr < g.rows.length; rr++) {
                if (Array.from(g.rows[rr].cells).some(hasControl)) {
                    total++;
                    if (rr <= r)
                        n = total;
                }
            }
            if (total > 1)
                rowLabel = "第" + n + "行";
        }
        if (rowLabel)
            parts.push(rowLabel);
        if (colLabel && colLabel !== rowLabel)
            parts.push(colLabel);
        if (!rowLabel && !colLabel)
            return { name: "", hasCol: false };
        return { name: parts.join(" · "), hasCol: !!colLabel };
    }
    function nameOf(el, role, useText) {
        const labelledby = el.getAttribute("aria-labelledby");
        if (labelledby) {
            const parts = labelledby.split(/\s+/).map(id => {
                const t = document.getElementById(id);
                return t ? t.textContent : "";
            }).filter(Boolean);
            if (parts.length)
                return clean(parts.join(" "), NAME_MAX);
        }
        const label = el.getAttribute("aria-label");
        if (label && label.trim())
            return clean(label, NAME_MAX);
        const tag = el.tagName;
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
            if (el.labels && el.labels.length) {
                const lab = clean(Array.from(el.labels).map(plainText).join(" "), NAME_MAX);
                if (lab)
                    return lab;
            }
            const ph = el.getAttribute("placeholder");
            if (ph)
                return clean(ph, NAME_MAX);
            const t = (el.type || "").toLowerCase();
            if (tag === "INPUT" && (t === "submit" || t === "button" || t === "reset"))
                return clean(el.value || t, NAME_MAX);
            if (el.title)
                return clean(el.title, NAME_MAX);
            const ctx = tableContextName(el);
            if (ctx)
                return clean(ctx, NAME_MAX);
        }
        if (tag === "IMG")
            return clean(el.getAttribute("alt") || el.title || imgFileName(el), NAME_MAX);
        if (role === "textbox" && el.isContentEditable) {
            const lab = orphanLabelFor(el);
            if (lab)
                return clean(lab, NAME_MAX);
            const ph = el.getAttribute("aria-placeholder") || el.getAttribute("data-placeholder")
                || el.getAttribute("placeholder");
            return clean(ph || el.title || "", NAME_MAX);
        }
        if (!FROM_CONTENT.has(role) && !useText)
            return clean(el.title || "", NAME_MAX);
        const text = clean(el.textContent, NAME_MAX);
        if (text)
            return text;
        if (el.title)
            return clean(el.title, NAME_MAX);
        const img = el.querySelector && el.querySelector("img[alt]");
        if (img)
            return clean(img.getAttribute("alt"), NAME_MAX);
        return "";
    }
    function imgFileName(el) {
        const src = el.currentSrc || el.getAttribute("src") || "";
        if (!src || /^(data|blob):/i.test(src))
            return "";
        let seg = "";
        try {
            seg = new URL(src, location.href).pathname.split("/").filter(Boolean).pop() || "";
        }
        catch (e) {
            return "";
        }
        try {
            return decodeURIComponent(seg);
        }
        catch (e) {
            return seg;
        }
    }
    function visible(el) {
        if (el.getAttribute("aria-hidden") === "true")
            return false;
        const cs = getComputedStyle(el);
        if (cs.display === "none" || cs.visibility === "hidden" || cs.visibility === "collapse")
            return false;
        if ((cs.position === "absolute" || cs.position === "fixed")
            && (cs.overflow === "hidden" || cs.clip !== "auto" || cs.clipPath !== "none")) {
            const r = el.getBoundingClientRect();
            if (r.width <= 1 && r.height <= 1 && !INTERACTIVE.has(roleOf(el)))
                return false;
        }
        return true;
    }
    function isA11yTwin(el, role) {
        if (role !== "option" && role !== "listbox")
            return false;
        if (el.tagName === "OPTION" || el.tagName === "SELECT")
            return false;
        const r = el.getBoundingClientRect();
        return r.width < 1 || r.height < 1;
    }
    function clickMarker(el) {
        let cs;
        try {
            cs = getComputedStyle(el);
        }
        catch (e) {
            return "";
        }
        if (cs.cursor === "pointer") {
            const p = el.parentElement;
            if (p && p.tagName !== "BODY" && p.tagName !== "HTML") {
                try {
                    if (getComputedStyle(p).cursor === "pointer")
                        return "";
                }
                catch (e) { }
            }
            return "[cursor=pointer]";
        }
        if (el.hasAttribute("tabindex") && el.tabIndex >= 0)
            return "[tabindex]";
        return "";
    }
    function pruneRefs() {
        for (const [id, el] of Array.from(refs)) {
            if (!el.isConnected) {
                refs.delete(id);
                elRefs.delete(el);
            }
        }
    }
    function assignRef(el) {
        const old = elRefs.get(el);
        if (old && refs.get(old) === el)
            return old;
        const id = "e" + (++refSeq);
        refs.set(id, el);
        elRefs.set(el, id);
        return id;
    }
    function lineFor(el, role, name, depth, withRef, click) {
        let line = "  ".repeat(depth) + "- " + role;
        if (name)
            line += " " + JSON.stringify(name);
        if (/^H[1-6]$/.test(el.tagName))
            line += " [level=" + el.tagName[1] + "]";
        if (withRef)
            line += " [ref=" + assignRef(el) + "]";
        if (click)
            line += " " + click;
        if (el.disabled || el.getAttribute("aria-disabled") === "true")
            line += " [disabled]";
        if (role === "checkbox" || role === "radio" || role === "switch" || role === "menuitemcheckbox"
            || role === "menuitemradio") {
            let st;
            if (el.tagName === "INPUT")
                st = el.indeterminate ? "mixed" : (el.checked ? "checked" : "unchecked");
            else {
                const a = (el.getAttribute("aria-checked") || "").toLowerCase();
                st = a === "true" ? "checked" : a === "mixed" ? "mixed" : "unchecked";
            }
            line += " [" + st + "]";
        }
        const pressed = el.getAttribute("aria-pressed");
        if (pressed === "true")
            line += " [pressed]";
        else if (pressed === "mixed")
            line += " [pressed=mixed]";
        const exp = el.getAttribute("aria-expanded");
        if (exp !== null)
            line += " [expanded=" + exp + "]";
        if (role === "textbox" || role === "searchbox" || role === "combobox"
            || role === "spinbutton" || role === "slider") {
            let v = el.value || "";
            if (!v && el.isContentEditable)
                v = el.innerText || "";
            if (!v && (role === "spinbutton" || role === "slider"))
                v = el.getAttribute("aria-valuenow") || "";
            if (v && isSecret(el))
                line += " [filled]";
            else if (v)
                line += " [value=" + JSON.stringify(clean(v, 50)) + "]";
        }
        if ((role === "option" && el.selected) || el.getAttribute("aria-selected") === "true")
            line += " [selected]";
        if (role === "button" && el.tagName === "SUMMARY" && exp === null && el.parentElement
            && el.parentElement.tagName === "DETAILS")
            line += " [expanded=" + (el.parentElement.open ? "true" : "false") + "]";
        const cur = el.getAttribute("aria-current");
        if (cur && cur !== "false")
            line += cur === "true" ? " [current]" : " [current=" + cur + "]";
        const sort = el.getAttribute("aria-sort");
        if (sort && sort !== "none")
            line += " [sort=" + sort + "]";
        if (el.getAttribute("aria-invalid") === "true")
            line += " [invalid]";
        if (el.required || el.getAttribute("aria-required") === "true")
            line += " [required]";
        if ((role === "textbox" || role === "searchbox" || role === "spinbutton")
            && (el.readOnly || el.getAttribute("aria-readonly") === "true"))
            line += " [readonly]";
        if (el.getAttribute("aria-busy") === "true")
            line += " [busy]";
        const ds = (el.getAttribute("data-state") || "").toLowerCase();
        if (ds && DATA_STATES.has(ds) && !/\[(checked|unchecked|mixed|pressed|selected|expanded=)/.test(line))
            line += " [state=" + ds + "]";
        try {
            const deco = getComputedStyle(el).textDecorationLine || "";
            if (deco.indexOf("line-through") >= 0)
                line += " [strikethrough]";
        }
        catch (e) { }
        return line;
    }
    const GRID_KIND = {
        textbox: "输入", searchbox: "输入", spinbutton: "输入", combobox: "下拉", listbox: "下拉",
        checkbox: "勾选", radio: "单选", switch: "开关", slider: "滑块",
        button: "按钮", link: "链接", img: "图",
    };
    function gridToken(el, role) {
        let t = GRID_KIND[role] + "[ref=" + assignRef(el) + "]";
        if (role === "checkbox" || role === "radio" || role === "switch") {
            const on = el.tagName === "INPUT" ? el.checked : el.getAttribute("aria-checked") === "true";
            return t + (on ? "✓" : "");
        }
        if (role === "button" || role === "link" || role === "img") {
            const n = nameOf(el, role, false);
            return n ? t + JSON.stringify(clean(n, 30)) : t;
        }
        let v = el.tagName === "SELECT"
            ? (el.selectedIndex >= 0 && el.options[el.selectedIndex] ? el.options[el.selectedIndex].text : "")
            : (el.value || "");
        v = String(v).trim();
        if (!v)
            return t;
        return isSecret(el) ? t + "（已填）" : t + "=" + JSON.stringify(clean(v, 30));
    }
    function gridCell(cell) {
        let out = "";
        const walkC = (n) => {
            if (n.nodeType === 3) {
                out += n.textContent;
                return;
            }
            if (n.nodeType !== 1 || SKIP_TAG.has(n.tagName) || !visible(n))
                return;
            const role = roleOf(n);
            if (GRID_KIND[role]) {
                out += " " + gridToken(n, role) + " ";
                return;
            }
            for (const c of n.childNodes)
                walkC(c);
        };
        for (const c of cell.childNodes)
            walkC(c);
        return out.replace(/\s+/g, " ").trim();
    }
    function edgeSig(cell) {
        const cs = getComputedStyle(cell);
        const kind = (style, width) => (parseFloat(width) > 0 && style !== "none" && style !== "hidden")
            ? (style === "double" ? "double" : "line") : "";
        return { top: kind(cs.borderTopStyle, cs.borderTopWidth),
            bottom: kind(cs.borderBottomStyle, cs.borderBottomWidth) };
    }
    function edgeMarks(cells) {
        const sigs = new Map();
        const count = { top: new Map(), bottom: new Map() };
        for (const cell of cells) {
            const s = edgeSig(cell);
            sigs.set(cell, s);
            for (const side of ["top", "bottom"])
                count[side].set(s[side], (count[side].get(s[side]) || 0) + 1);
        }
        const usual = {};
        for (const side of ["top", "bottom"]) {
            let best = "", n = -1;
            for (const [k, v] of count[side])
                if (v > n) {
                    best = k;
                    n = v;
                }
            usual[side] = best;
        }
        const mark = { line: "▁", double: "═" };
        const out = new Map();
        for (const [cell, s] of sigs) {
            const m = { before: "", after: "" };
            if (s.top && s.top !== usual.top)
                m.before = s.top === "double" ? "═" : "▔";
            if (s.bottom && s.bottom !== usual.bottom)
                m.after = mark[s.bottom];
            if (m.before || m.after)
                out.set(cell, m);
        }
        return out;
    }
    function gridRows(table) {
        if (table.querySelector("table"))
            return null;
        const own = Array.from(table.querySelectorAll(FORM_CONTROL_SEL))
            .some(el => el.closest("table") === table && visible(el));
        if (!own)
            return null;
        const g = tableGrid(table);
        if (!g)
            return null;
        const marks = edgeMarks(new Set(g.pos.keys()));
        const out = [];
        g.rows.forEach((tr, r) => {
            if (!visible(tr))
                return;
            const cells = [];
            let prev = null;
            for (const cell of g.grid[r] || []) {
                if (cell === prev)
                    continue;
                prev = cell;
                if (!cell) {
                    cells.push("");
                    continue;
                }
                const p = g.pos.get(cell);
                if (p && p.r < r) {
                    cells.push("↑");
                    continue;
                }
                const m = marks.get(cell);
                cells.push(m ? m.before + gridCell(cell) + m.after : gridCell(cell));
            }
            if (cells.some(c => c && c !== "↑"))
                out.push("| " + cells.join(" | ") + " |");
        });
        return out.length ? out : null;
    }
    function snapshot(opts) {
        opts = opts || {};
        const mode = opts.mode || "interactive";
        const maxDepth = opts.maxDepth != null ? opts.maxDepth : 12;
        const maxChars = opts.maxChars != null ? opts.maxChars : 12000;
        const t0 = performance.now();
        pruneRefs();
        if (opts.__seed)
            refSeq = Math.max(refSeq, opts.__seed);
        let root = document.body;
        if (opts.rootRef) {
            const r = refs.get(opts.rootRef);
            if (!r || !r.isConnected)
                return { ok: false, error: "rootRef 不存在或已脱离页面（重新 snapshot）" };
            root = r;
        }
        generation++;
        if (!root)
            return { ok: false, error: "没有 body" };
        let r = walkTree(root, mode, maxDepth, maxChars);
        let hiddenText = 0;
        if (mode === "interactive" && !r.state.truncated && r.state.textChars > 0) {
            if (!r.lines.length || r.state.textChars <= INLINE_TEXT_CHARS)
                r = walkTree(root, mode, maxDepth, maxChars, true);
            hiddenText = r.state.textChars - r.state.textShown;
        }
        const { lines, state } = r;
        const tree = lines.join("\n");
        return {
            ok: true, generation, mode, docId, nextSeq: refSeq,
            url: location.href, title: document.title, contentType: document.contentType,
            tree,
            stats: {
                chars: tree.length, lines: lines.length, nodesVisited: state.nodes,
                refs: refs.size, truncated: state.truncated, hiddenText,
                rest: state.truncated && state.cutEl ? restAfter(root, state.cutEl) : null,
                jsMs: Math.round((performance.now() - t0) * 100) / 100,
            },
        };
    }
    const INLINE_TEXT_CHARS = 600;
    const INLINE_NODE_CHARS = 2000;
    function walkTree(root, mode, maxDepth, maxChars, withText) {
        const lines = [];
        const state = { chars: 0, truncated: false, nodes: 0, kept: 0, textChars: 0, textShown: 0 };
        let foldActive = false, foldLeft = 0, foldSkipped = 0;
        function emit(line, el) {
            state.chars += line.length + 1;
            if (state.chars > maxChars) {
                state.truncated = true;
                if (el && !state.cutEl)
                    state.cutEl = el;
                return false;
            }
            lines.push(line);
            state.kept++;
            return true;
        }
        let named = 0;
        function walk(el, depth) {
            if (state.truncated || state.nodes >= WALK_NODE_CAP)
                return false;
            state.nodes++;
            if (SKIP_TAG.has(el.tagName) || !visible(el))
                return false;
            const role = roleOf(el);
            if (role === "hidden" || role === "presentation")
                return false;
            if (isA11yTwin(el, role)) {
                for (const c of el.childNodes)
                    if (c.nodeType === 1)
                        walk(c, depth);
                return false;
            }
            if (el.tagName === "TABLE" && depth <= maxDepth) {
                const grid = gridRows(el);
                if (grid) {
                    const ind = "  ".repeat(depth);
                    const head = state.gridSeen ? "- table（按行列排）"
                        : "- table（按行列排：| 分格；「种类[ref=eN]=值」是能操作的格子；↑ 是上一行合并下来的；"
                            + "格子后面的 ▁ / ═ 是下划线 / 双下划线、前面的 ▔ / ═ 是上边线，会计表里常表示小计 / 合计）";
                    state.gridSeen = true;
                    if (!emit(ind + head, el))
                        return false;
                    for (const row of grid)
                        if (!emit(ind + "  " + row, el))
                            return false;
                    return true;
                }
            }
            if (foldActive && role === "link") {
                if (foldLeft > 0)
                    foldLeft--;
                else {
                    foldSkipped++;
                    return false;
                }
            }
            const isFoldLandmark = (role === "contentinfo" || role === "banner");
            const saved = isFoldLandmark ? { foldActive, foldLeft, foldSkipped } : null;
            if (isFoldLandmark) {
                foldActive = true;
                foldLeft = FOLD_LINK_LIMIT;
                foldSkipped = 0;
            }
            const collapsedSelect = (role === "combobox" && el.tagName === "SELECT"
                && !el.multiple && el.getAttribute("aria-expanded") !== "true");
            let selectSkipped = 0, isNamed = false;
            try {
                let selfLine = null;
                const isInteractive = INTERACTIVE.has(role);
                const click = (!isInteractive && !LANDMARK.has(role) && role !== "heading" && role !== "img")
                    ? clickMarker(el) : "";
                const withRef = isInteractive || LANDMARK.has(role) || role === "heading" || role === "img" || !!click;
                if (mode === "interactive") {
                    if (isInteractive || LANDMARK.has(role) || role === "heading" || role === "img" || click)
                        selfLine = lineFor(el, role, nameOf(el, role, !!click), depth, withRef, click);
                    isNamed = selfLine !== null && !LANDMARK.has(role);
                    if (isNamed)
                        named++;
                }
                else {
                    if (role !== "generic" || click)
                        selfLine = lineFor(el, role, nameOf(el, role, !!click), depth, withRef, click);
                    else if (TEXT_LEAF.has(el.tagName) || (!el.children.length && el.textContent.trim())) {
                        const t = clean(el.textContent, 200);
                        if (t)
                            selfLine = "  ".repeat(depth) + "- text: " + JSON.stringify(t);
                    }
                }
                const lineIdx = lines.length;
                if (selfLine !== null && depth <= maxDepth) {
                    if (!emit(selfLine, el))
                        return false;
                }
                const before = lines.length;
                const childDepth = selfLine !== null && depth <= maxDepth ? depth + 1 : depth;
                const walkChild = (c) => {
                    if (collapsedSelect && c.tagName === "OPTION" && !c.selected) {
                        selectSkipped++;
                        return;
                    }
                    walk(c, childDepth);
                };
                const walkNode = (c) => {
                    if (c.nodeType === 3) {
                        if (mode === "all" ? selfLine !== null : named)
                            return;
                        const t = clean(c.textContent, mode === "all" ? 200 : Infinity);
                        if (!t)
                            return;
                        const shown = mode === "all" ? t : clean(t, INLINE_NODE_CHARS);
                        state.textChars += t.length;
                        if ((mode === "all" || withText) && emit("  ".repeat(childDepth) + "- text: " + JSON.stringify(shown), el))
                            state.textShown += Math.min(t.length, INLINE_NODE_CHARS);
                        return;
                    }
                    if (c.nodeType === 1)
                        walkChild(c);
                };
                if (el.shadowRoot)
                    for (const c of el.shadowRoot.childNodes)
                        walkNode(c);
                for (const c of el.childNodes)
                    walkNode(c);
                if (collapsedSelect && selectSkipped > 0 && depth <= maxDepth)
                    emit("  ".repeat(childDepth) + "- text: " + JSON.stringify("…还有 " + selectSkipped + " 个选项（收起，用 browser_find 查）"));
                if (mode === "interactive" && selfLine !== null && lines.length === before
                    && !isInteractive && !click && role !== "heading" && role !== "img") {
                    lines.splice(lineIdx, 1);
                    state.kept--;
                }
                return lines.length > lineIdx || (selfLine !== null && lines.length === before);
            }
            finally {
                if (isNamed)
                    named--;
                if (isFoldLandmark) {
                    if (foldSkipped > 0 && !state.truncated && depth <= maxDepth)
                        emit("  ".repeat(depth + 1) + "- text: " + JSON.stringify("…还有 " + foldSkipped + " 个链接，用 browser_find 查"));
                    foldActive = saved.foldActive;
                    foldLeft = saved.foldLeft;
                    foldSkipped = saved.foldSkipped;
                }
            }
        }
        walk(root, 0);
        return { lines, state };
    }
    const REST_CAP = 6000;
    function restAfter(root, cutEl) {
        const rest = { img: 0, field: 0, button: 0, link: 0, heading: 0 };
        let n = 0;
        for (const el of root.querySelectorAll("img,[role=img],input,select,textarea,button,[role=button],a[href],h1,h2,h3,h4,h5,h6")) {
            if (++n > REST_CAP)
                break;
            if (el !== cutEl && !cutEl.contains(el)
                && !(cutEl.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING))
                continue;
            if (!visible(el) || el.closest("[aria-hidden=true]"))
                continue;
            const role = roleOf(el);
            if (role === "hidden" || role === "presentation")
                continue;
            if (role === "img")
                rest.img++;
            else if (role === "button")
                rest.button++;
            else if (role === "link")
                rest.link++;
            else if (role === "heading")
                rest.heading++;
            else if (INTERACTIVE.has(role))
                rest.field++;
        }
        return rest;
    }
    function resolve(ref) {
        const el = refs.get(ref);
        if (!el)
            return { ok: false, error: "ref 不存在: " + ref + "（页面变了就重新 snapshot）" };
        if (!el.isConnected)
            return { ok: false, error: "ref 已脱离页面: " + ref };
        return { ok: true, el };
    }
    function activatable(el) {
        let n = el;
        while (n && n.nodeType === 1) {
            const tag = n.tagName;
            const typ = (n.type || "").toLowerCase();
            if (tag === "BUTTON" || tag === "SUMMARY")
                return n;
            if (tag === "LABEL")
                return n.control || n;
            if (tag === "INPUT" && (typ === "submit" || typ === "image"))
                return n;
            if (tag === "A" && n.hasAttribute("href"))
                return n;
            if ((n.getAttribute("role") || "").trim() === "button")
                return n;
            if (n.hasAttribute("onclick"))
                return n;
            if (n !== el && isClickBox(n, el))
                return n;
            if (n.parentElement)
                n = n.parentElement;
            else {
                const root = n.getRootNode();
                n = root && root.host ? root.host : null;
            }
        }
        return el;
    }
    const CONTROLS = "a[href],button,input,select,textarea,summary,[onclick],[contenteditable],[role=button],"
        + "[role=link],[role=menuitem],[role=tab],[role=option],[role=checkbox],[role=radio],[role=switch]";
    function isClickBox(n, el) {
        if (n === document.body || n === document.documentElement)
            return false;
        if (INTERACTIVE.has(roleOf(el)) || el.isContentEditable)
            return false;
        return clickMarker(n) === "[cursor=pointer]" && !n.querySelector(CONTROLS);
    }
    function isEditable(el) {
        if (el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable)
            return true;
        return el.tagName === "INPUT"
            && !/^(submit|image|button|reset|checkbox|radio|file|color|range)$/.test((el.type || "").toLowerCase());
    }
    function formOf(el) {
        return el.form || (el.closest ? el.closest("form") : null);
    }
    function defaultSubmitName(form) {
        const els = Array.from((form && form.elements) || []);
        const b = els.find(e => (e.tagName === "BUTTON" && (e.type || "submit") === "submit")
            || (e.tagName === "INPUT" && (e.type === "submit" || e.type === "image")));
        return b ? nameOf(b, roleOf(b), true) : "";
    }
    function fingerprint(el) {
        const a = activatable(el);
        const form = formOf(a);
        return JSON.stringify({
            tag: a.tagName, type: (a.type || a.getAttribute("type") || "").toLowerCase(),
            role: roleOf(a), name: nameOf(a, roleOf(a), !!clickMarker(a)),
            method: form ? (form.getAttribute("method") || "get").toLowerCase() : "",
            action: form ? (form.getAttribute("action") || "") : "",
            btnMethod: a.getAttribute ? (a.getAttribute("formmethod") || "").toLowerCase() : "",
            btnAction: a.getAttribute ? (a.getAttribute("formaction") || "") : "",
            href: a.getAttribute ? (a.getAttribute("href") || "") : "",
        });
    }
    function info(opts) {
        const r = resolve(opts && opts.ref);
        if (!r.ok)
            return r;
        return { ok: true, ref: opts.ref, ...infoOf(r.el) };
    }
    function infoOf(el) {
        const a = activatable(el);
        const role = roleOf(a);
        const form = formOf(a);
        return {
            docId, fp: fingerprint(el),
            selfTag: el.tagName.toLowerCase(), editable: isEditable(el),
            tag: a.tagName.toLowerCase(),
            type: (a.type || a.getAttribute("type") || "").toLowerCase(),
            role, name: nameOf(a, role, !!clickMarker(a)),
            inForm: !!form,
            formMethod: form ? (form.getAttribute("method") || "get").toLowerCase() : "",
            formMethodSet: form ? form.hasAttribute("method") : false,
            submitName: form ? defaultSubmitName(form) : "",
            formAction: form ? (form.getAttribute("action") || "") : "",
            btnFormMethod: (a.getAttribute("formmethod") || "").toLowerCase(),
            btnFormAction: a.getAttribute("formaction") || "",
        };
    }
    function checkExpect(opts, el) {
        const expect = opts && opts.expect;
        if (!expect)
            return null;
        if (expect.doc && expect.doc !== docId)
            return { ok: false, error: "ref 已失效：页面已换文档，重新 browser_snapshot 拿新 ref" };
        if (expect.fp && expect.fp !== fingerprint(el))
            return { ok: false, error: "元素自批准后已被页面修改（结构指纹不一致），重新 browser_snapshot" };
        return null;
    }
    const arrival = { el: null, down: false, click: false };
    function within(node, el) {
        for (let n = node; n; n = n.parentElement || (n.getRootNode && n.getRootNode().host) || null)
            if (n === el)
                return true;
        return false;
    }
    function sameWidget(hit, el) {
        let a = el;
        for (let i = 0; i < 3; i++) {
            a = a.parentElement || (a.getRootNode && a.getRootNode().host) || null;
            if (!a || a === document.body || a === document.documentElement)
                return false;
            if (within(hit, a))
                return true;
        }
        return false;
    }
    function hitAt(x, y) {
        let hit = document.elementFromPoint(x, y);
        while (hit && hit.shadowRoot) {
            const inner = hit.shadowRoot.elementFromPoint(x, y);
            if (!inner || inner === hit)
                break;
            hit = inner;
        }
        return hit;
    }
    for (const t of ["pointerdown", "mousedown", "click"])
        window.addEventListener(t, e => {
            const el = arrival.el;
            if (!el || !e.isTrusted)
                return;
            if (within(e.target, el) || within(el, e.target) || sameWidget(e.target, el)) {
                if (t === "click")
                    arrival.click = true;
                else
                    arrival.down = true;
            }
        }, true);
    function pointOf(opts) {
        const r = resolve(opts && opts.ref);
        if (!r.ok)
            return r;
        const el = r.el;
        const bad = checkExpect(opts, el);
        if (bad)
            return bad;
        arrival.el = null;
        if (el.tagName === "OPTION")
            return { ok: true, synthetic: true, why: "option" };
        el.scrollIntoView({ block: "center", inline: "center" });
        const rect = el.getBoundingClientRect();
        if (rect.width < 1 || rect.height < 1)
            return { ok: true, synthetic: true, why: "no-box" };
        const pts = [[0.5, 0.5], [0.25, 0.5], [0.75, 0.5], [0.5, 0.25], [0.5, 0.75]];
        let blocker = null, bx = 0, by = 0;
        for (const [fx, fy] of pts) {
            const x = rect.left + rect.width * fx, y = rect.top + rect.height * fy;
            if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight)
                continue;
            const hit = hitAt(x, y);
            if (!hit)
                continue;
            if (within(hit, el) || within(el, hit) || sameWidget(hit, el)) {
                arrival.el = el;
                arrival.down = false;
                arrival.click = false;
                return { ok: true, x, y };
            }
            if (!blocker) {
                blocker = hit;
                bx = x;
                by = y;
            }
        }
        if (blocker)
            return { ok: false, occluded: true, error: "元素被别的东西挡住了", by: describe(blocker), x: bx, y: by };
        return { ok: true, synthetic: true, why: "offscreen" };
    }
    function anchorOf(opts) {
        const r = resolve(opts && opts.ref);
        if (!r.ok)
            return r;
        const rect = r.el.getBoundingClientRect();
        if (rect.bottom < 0 || rect.top > innerHeight || rect.width < 1)
            return { ok: false, error: "不在可见区域" };
        return { ok: true, x: Math.min(rect.right - 6, innerWidth - 12), y: rect.top + rect.height / 2 };
    }
    function pointArrived() {
        return { ok: true, down: arrival.down, click: arrival.click };
    }
    function describeAt(opts) {
        opts = opts || {};
        pruneRefs();
        if (opts.__seed)
            refSeq = Math.max(refSeq, opts.__seed);
        const x = Number(opts.x), y = Number(opts.y);
        if (!isFinite(x) || !isFinite(y) || x < 0 || y < 0 || x >= innerWidth || y >= innerHeight)
            return { ok: false, error: "坐标不在可见区域里（本视口 " + innerWidth + "×" + innerHeight + "）" };
        const hit = hitAt(x, y);
        if (!hit)
            return { ok: false, error: "这一点上没有元素" };
        if (hit.tagName === "IFRAME" || hit.tagName === "FRAME") {
            const all = Array.from(document.querySelectorAll("iframe, frame"));
            return { ok: true, iframe: all.indexOf(hit), docId };
        }
        arrival.el = hit;
        arrival.down = false;
        arrival.click = false;
        const ref = assignRef(hit);
        const role = roleOf(hit);
        return { ok: true, x, y, ref, docId, nextSeq: refSeq,
            desc: describe(hit), info: infoOf(hit),
            interactive: INTERACTIVE.has(role) || !!clickMarker(hit) };
    }
    function click(opts) {
        const r = resolve(opts && opts.ref);
        if (!r.ok)
            return r;
        const el = r.el;
        const bad = checkExpect(opts, el);
        if (bad)
            return bad;
        if (el.tagName === "OPTION") {
            const sel = el.closest("select");
            if (sel) {
                sel.value = el.value;
                el.selected = true;
                sel.dispatchEvent(new Event("input", { bubbles: true }));
                sel.dispatchEvent(new Event("change", { bubbles: true }));
                return { ok: true, role: "option", name: nameOf(el, "option"), value: sel.value };
            }
        }
        el.scrollIntoView({ block: "center", inline: "center" });
        if (el.focus)
            el.focus();
        const btn = (opts && opts.button) || "left";
        const mods = (opts && opts.modifiers) || [];
        if (btn === "left" && !(opts && opts.double) && !mods.length) {
            el.click();
        }
        else {
            const r = el.getBoundingClientRect();
            const code = { left: 0, middle: 1, right: 2 }[btn];
            const init = { bubbles: true, cancelable: true, composed: true, view: window,
                button: code, buttons: 1 << [0, 2, 1][code],
                clientX: r.left + r.width / 2, clientY: r.top + r.height / 2,
                ctrlKey: mods.includes("Control"), shiftKey: mods.includes("Shift"),
                altKey: mods.includes("Alt"), metaKey: mods.includes("Meta") };
            const fire = (type, extra) => el.dispatchEvent(new MouseEvent(type, Object.assign({}, init, extra)));
            const once = (detail) => {
                fire("mousedown", { detail });
                fire("mouseup", { detail, buttons: 0 });
                fire(btn === "left" ? "click" : "auxclick", { detail, buttons: 0 });
            };
            once(1);
            if (opts && opts.double) {
                once(2);
                fire("dblclick", { detail: 2, buttons: 0 });
            }
            if (btn === "right")
                fire("contextmenu", { buttons: 0 });
        }
        const role = roleOf(el);
        return { ok: true, role, name: nameOf(el, role) };
    }
    function type(opts) {
        opts = opts || {};
        const r = resolve(opts.ref);
        if (!r.ok)
            return r;
        const el = r.el;
        const bad = checkExpect(opts, el);
        if (bad)
            return bad;
        const text = opts.text || "";
        if (el.tagName === "SELECT") {
            const want = String(text);
            const opt = Array.from(el.options).find(o => o.value === want || (o.textContent || "").trim() === want);
            if (!opt) {
                return { ok: false, error: "select 没有匹配的选项",
                    options: Array.from(el.options).slice(0, 50).map(o => clean(o.value || o.textContent || "", 80)) };
            }
            el.value = opt.value;
            opt.selected = true;
            el.dispatchEvent(new Event("input", { bubbles: true }));
            el.dispatchEvent(new Event("change", { bubbles: true }));
            return { ok: true, value: el.value };
        }
        if (!el.isContentEditable && el.tagName !== "INPUT" && el.tagName !== "TEXTAREA")
            return { ok: false, error: "这个元素不能直接输入文字（不是输入框，也不是可编辑区）："
                    + "先点它，再在快照里找里面真正的输入框" };
        el.scrollIntoView({ block: "center" });
        el.focus();
        if (el.isContentEditable) {
            if (opts.clear !== false)
                el.textContent = "";
            el.textContent += text;
            el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
        }
        else {
            const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
            const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
            setter.call(el, opts.clear === false ? el.value + text : text);
            el.dispatchEvent(new Event("input", { bubbles: true }));
            el.dispatchEvent(new Event("change", { bubbles: true }));
        }
        if (opts.submit) {
            const form = el.form || el.closest("form");
            if (form && form.requestSubmit)
                form.requestSubmit();
            else
                pressEnter(el);
        }
        if (isSecret(el))
            return { ok: true, secret: true, filled: !!el.value };
        return { ok: true, value: (el.value || el.textContent || "").slice(0, 100) };
    }
    function pressEnter(el) {
        for (const type of ["keydown", "keypress", "keyup"]) {
            el.dispatchEvent(new KeyboardEvent(type, {
                key: "Enter", code: "Enter", bubbles: true, cancelable: true,
                keyCode: 13, which: 13, charCode: type === "keypress" ? 13 : 0,
            }));
        }
    }
    function find(opts) {
        opts = opts || {};
        pruneRefs();
        if (opts.__seed)
            refSeq = Math.max(refSeq, opts.__seed);
        const text = opts.text || "";
        const limit = opts.limit || 20;
        const q = text.toLowerCase();
        const out = [];
        const stack = Array.from(document.body.children);
        let visited = 0;
        while (stack.length && out.length < limit && visited < WALK_NODE_CAP) {
            const el = stack.pop();
            visited++;
            if (SKIP_TAG.has(el.tagName) || !visible(el))
                continue;
            if (el.shadowRoot)
                stack.push(...el.shadowRoot.children);
            stack.push(...el.children);
            const role = roleOf(el);
            if (role === "hidden" || role === "presentation")
                continue;
            const click = role === "generic" ? clickMarker(el) : "";
            if (role === "generic" && !click)
                continue;
            if (isA11yTwin(el, role))
                continue;
            const name = nameOf(el, role, !!click);
            const hay = (name + " " + (el.getAttribute("placeholder") || "")).toLowerCase();
            if (!hay.includes(q))
                continue;
            const kids = (el.shadowRoot ? Array.from(el.shadowRoot.children) : Array.from(el.children));
            if (kids.some(c => visible(c) && (roleOf(c) !== "generic" || clickMarker(c))
                && nameOf(c, roleOf(c), !!clickMarker(c)).toLowerCase().includes(q)))
                continue;
            const m = { ref: assignRef(el), role, name, tag: el.tagName.toLowerCase() };
            if (click)
                m.click = click;
            if (role === "link") {
                const href = el.getAttribute("href") || "";
                if (href)
                    m.href = href.slice(0, 200);
            }
            out.push(m);
        }
        return { ok: true, query: text, matches: out, count: out.length, url: location.href, docId, nextSeq: refSeq };
    }
    function readText(opts) {
        opts = opts || {};
        const maxChars = opts.maxChars || 8000;
        let parts, source;
        const main = document.querySelector("main, [role=main]");
        if (main) {
            parts = [main.innerText || ""];
            source = main.tagName.toLowerCase();
        }
        else {
            const arts = Array.from(document.querySelectorAll("article"));
            if (arts.length) {
                parts = arts.map(a => a.innerText || "");
                source = "article*" + arts.length;
            }
            else {
                parts = [document.body.innerText || ""];
                source = "body";
            }
        }
        const roots = main ? [main] : (source === "body" ? [document.body] : Array.from(document.querySelectorAll("article")));
        const DLG = "dialog[open], [role=dialog], [role=alertdialog]";
        const shown = [], dlgParts = [];
        for (const d of document.querySelectorAll(DLG)) {
            if (roots.some(r => r.contains(d)) || shown.some(s => s.contains(d)))
                continue;
            const rect = d.getBoundingClientRect();
            const t = (d.innerText || "").trim();
            if (rect.width < 1 || rect.height < 1 || !t)
                continue;
            shown.push(d);
            const name = nameOf(d, "dialog", false);
            dlgParts.push("【打开着的对话框" + (name ? "「" + name + "」" : "") + "】\n" + t);
        }
        if (dlgParts.length)
            parts = [...dlgParts, "【对话框后面的页面】", ...parts];
        let text = parts.join("\n\n").replace(/\n{3,}/g, "\n\n").trim();
        const truncated = text.length > maxChars;
        if (truncated)
            text = text.slice(0, maxChars);
        return { ok: true, chars: text.length, truncated, text, source, url: location.href };
    }
    function act(opts) {
        const steps = (opts && opts.steps) || [];
        const results = [];
        for (let i = 0; i < steps.length; i++) {
            const s = steps[i];
            let r;
            if (s.op === "click")
                r = click(s);
            else if (s.op === "type")
                r = type(s);
            else
                r = { ok: false, error: "未知 op: " + s.op };
            results.push({ op: s.op, ref: s.ref, ...r });
            if (!r.ok)
                return { ok: false, stoppedAt: i, results };
        }
        return { ok: true, results };
    }
    function fieldKind(el) {
        if (el.tagName === "SELECT")
            return "select";
        if (el.tagName === "TEXTAREA")
            return "text";
        if (el.tagName === "INPUT") {
            const t = (el.type || "text").toLowerCase();
            if (t === "checkbox")
                return "checkbox";
            if (t === "radio")
                return "radio";
            if (["submit", "button", "reset", "image", "file", "hidden"].includes(t))
                return "";
            return "text";
        }
        if (el.isContentEditable)
            return "text";
        const role = roleOf(el);
        if (role === "checkbox" || role === "switch")
            return "checkbox";
        if (role === "radio")
            return "radio";
        return "";
    }
    function isChecked(el) {
        if (el.tagName === "INPUT")
            return !!el.checked;
        return (el.getAttribute("aria-checked") || "").toLowerCase() === "true";
    }
    function fillInfo(opts) {
        const out = [];
        for (const ref of (opts && opts.refs) || []) {
            const r = resolve(ref);
            if (!r.ok) {
                out.push({ ref, ok: false, error: r.error });
                continue;
            }
            const kind = fieldKind(r.el);
            out.push({ ref, ok: true, kind, secret: isSecret(r.el),
                disabled: !!(r.el.disabled || r.el.getAttribute("aria-disabled") === "true"),
                ...infoOf(r.el) });
        }
        return { ok: true, docId, items: out };
    }
    function focusMove(el, on) {
        const type = on ? "focus" : "blur";
        let got = false;
        const seen = () => { got = true; };
        el.addEventListener(type, seen, true);
        if (on)
            el.focus();
        else
            el.blur();
        el.removeEventListener(type, seen, true);
        if (got)
            return;
        el.dispatchEvent(new FocusEvent(type, { bubbles: false }));
        el.dispatchEvent(new FocusEvent(on ? "focusin" : "focusout", { bubbles: true }));
    }
    function fill(opts) {
        const results = [];
        for (const f of (opts && opts.fields) || []) {
            const r = resolve(f.ref);
            if (!r.ok) {
                results.push({ ref: f.ref, ok: false, error: r.error });
                continue;
            }
            const el = r.el;
            const bad = checkExpect(f, el);
            if (bad) {
                results.push({ ref: f.ref, ...bad });
                continue;
            }
            const kind = fieldKind(el);
            if (kind === "text" || kind === "select") {
                focusMove(el, true);
                const t = type({ ref: f.ref, text: String(f.value), clear: true });
                focusMove(el, false);
                if (t.ok && !t.secret)
                    t.value = (el.value || el.textContent || "").slice(0, 100);
                results.push({ ref: f.ref, kind, ...t });
                continue;
            }
            if (kind === "checkbox" || kind === "radio") {
                const want = !!f.value;
                if (isChecked(el) === want) {
                    results.push({ ref: f.ref, kind, ok: true, checked: want, unchanged: true });
                    continue;
                }
                if (kind === "radio" && !want) {
                    results.push({ ref: f.ref, kind, ok: false,
                        error: "单选框不能直接取消：选同一组里的另一个" });
                    continue;
                }
                el.scrollIntoView({ block: "center" });
                el.click();
                const now = isChecked(el);
                results.push(now === want
                    ? { ref: f.ref, kind, ok: true, checked: now }
                    : { ref: f.ref, kind, ok: false, checked: now, error: "点了但勾选状态没变（页面拦下了）" });
                continue;
            }
            results.push({ ref: f.ref, ok: false, error: "不是能填的字段" });
        }
        return { ok: true, docId, results };
    }
    const consoleBuf = [];
    const push = (level, text) => {
        consoleBuf.push({ level, text: String(text).slice(0, 2000), t: Date.now() });
        if (consoleBuf.length > 200)
            consoleBuf.shift();
    };
    window.addEventListener("error", e => {
        const t = e.target;
        if (t && t !== window && t.tagName &&
            ["IMG", "SCRIPT", "LINK", "IFRAME"].includes(t.tagName)) {
            push("error", "资源加载失败: " + (t.src || t.href || "(unknown)"));
        }
        else if (e.message) {
            push("error", (e.message || "error") + " @ " + (e.filename || "") + ":" + (e.lineno || 0));
        }
    }, true);
    window.addEventListener("unhandledrejection", e => push("error", "unhandledrejection: " + (e.reason && (e.reason.stack || e.reason.message) || e.reason)));
    const VISUAL_PROPS = ["display", "visibility", "opacity", "color", "backgroundColor",
        "backgroundImage", "textDecorationLine", "fontWeight", "fontStyle", "borderTopColor",
        "borderRightColor", "borderBottomColor", "borderLeftColor", "outlineStyle", "outlineColor",
        "boxShadow", "transform", "filter"];
    const PSEUDO_PROPS = ["content", "color", "backgroundColor", "display"];
    const CSS_NAME = (p) => p.replace(/[A-Z]/g, c => "-" + c.toLowerCase());
    const SCOPE_CAP = 120;
    const MUT_CAP = 4000;
    let mutObs = null;
    let mutated = new Set();
    let busy = new WeakSet();
    let baseline = null;
    function noteRecords(records) {
        for (const m of records) {
            if (m.type !== "attributes")
                continue;
            if (mutated.size < MUT_CAP)
                mutated.add(m.target);
        }
    }
    function ensureObserver() {
        if (mutObs || !document.documentElement)
            return;
        mutObs = new MutationObserver(noteRecords);
        mutObs.observe(document.documentElement, { subtree: true, attributes: true });
    }
    if (document.readyState === "loading")
        document.addEventListener("DOMContentLoaded", ensureObserver, { once: true });
    else
        ensureObserver();
    function drainMutations() {
        if (mutObs)
            noteRecords(mutObs.takeRecords());
        const out = mutated;
        mutated = new Set();
        return out;
    }
    function rendered(el) {
        return el.isConnected && el.getClientRects().length > 0;
    }
    function loopingProps(el) {
        const skip = new Set();
        try {
            for (const a of el.getAnimations()) {
                const timing = a.effect && a.effect.getComputedTiming ? a.effect.getComputedTiming() : null;
                if (!timing || timing.iterations !== Infinity)
                    continue;
                const kf = a.effect.getKeyframes ? a.effect.getKeyframes() : [];
                for (const f of kf)
                    for (const k of Object.keys(f))
                        skip.add(k);
            }
        }
        catch (e) { }
        return skip;
    }
    function styleOf(el) {
        const cs = getComputedStyle(el);
        const st = {};
        for (const p of VISUAL_PROPS)
            st[p] = cs[p];
        const pseudo = {};
        for (const which of ["::before", "::after"]) {
            const ps = getComputedStyle(el, which);
            if (ps.content && ps.content !== "none" && ps.content !== "normal")
                for (const p of PSEUDO_PROPS)
                    pseudo[which + " " + p] = ps[p];
        }
        return { st, pseudo };
    }
    function scopeOf(target) {
        const set = new Set();
        let root = target;
        for (let i = 0; i < 2 && root.parentElement && root.parentElement !== document.body; i++)
            root = root.parentElement;
        const chain = [];
        for (let a = root.parentElement; a && a !== document.documentElement; a = a.parentElement)
            chain.unshift(a);
        for (const a of chain)
            set.add(a);
        const queue = [root];
        while (queue.length && set.size < SCOPE_CAP) {
            const el = queue.shift();
            if (SKIP_TAG.has(el.tagName))
                continue;
            set.add(el);
            for (const c of el.children)
                queue.push(c);
        }
        const ids = (target.getAttribute("aria-controls") || "").split(/\s+/).filter(Boolean);
        if (target.control)
            set.add(target.control);
        for (const id of ids) {
            const t = document.getElementById(id);
            if (t)
                set.add(t);
        }
        if (!set.has(target))
            set.add(target);
        return Array.from(set);
    }
    function watchPrepare(opts) {
        ensureObserver();
        busy = new WeakSet();
        for (const el of drainMutations())
            busy.add(el);
        baseline = null;
        const r = resolve(opts && opts.ref);
        if (!r.ok)
            return r;
        r.el.scrollIntoView({ block: "center", inline: "center" });
        if (r.el.focus)
            r.el.focus();
        return { ok: true };
    }
    function finiteRunning(scope) {
        const set = new Set(scope);
        const out = [];
        try {
            for (const a of document.getAnimations()) {
                const t = a.effect && a.effect.target;
                if (!t || !set.has(t) || a.playState !== "running")
                    continue;
                const timing = a.effect.getComputedTiming();
                if (!isFinite(timing.endTime))
                    continue;
                const left = timing.endTime - (timing.localTime || 0);
                if (left > 0)
                    out.push({ el: t, left });
            }
        }
        catch (e) { }
        return out;
    }
    function watchSettling(opts) {
        const r = resolve(opts && opts.ref);
        if (!r.ok)
            return r;
        const running = finiteRunning(scopeOf(r.el));
        return { ok: true, ms: Math.ceil(running.reduce((m, x) => Math.max(m, x.left), 0)) };
    }
    function watchBaseline(opts) {
        const r = resolve(opts && opts.ref);
        if (!r.ok)
            return r;
        drainMutations();
        const scope = scopeOf(r.el);
        let still = 0;
        for (const x of finiteRunning(scope)) {
            busy.add(x.el);
            still++;
        }
        const items = scope.map(el => ({ el, ...styleOf(el) }));
        baseline = { target: r.el, items, docId };
        return { ok: true, scope: items.length, still };
    }
    function describe(el) {
        const role = roleOf(el);
        let name = nameOf(el, role);
        if (!name)
            name = clean(el.textContent, 40);
        let d = role === "generic" ? el.tagName.toLowerCase() : role;
        if (name)
            d += " " + JSON.stringify(name);
        const ref = elRefs.get(el);
        if (ref && refs.get(ref) === el)
            d += " [ref=" + ref + "]";
        return d;
    }
    function watchReport() {
        if (!baseline || baseline.docId !== docId)
            return { ok: false, error: "没有动作前的样式基线" };
        const after = drainMutations();
        const changed = [];
        let busyCount = 0;
        const seen = new Map();
        for (const it of baseline.items) {
            const el = it.el;
            if (!el.isConnected)
                continue;
            const now = styleOf(el);
            const loop = loopingProps(el);
            const diffs = [];
            for (const p of VISUAL_PROPS) {
                if (loop.has(p))
                    continue;
                if (it.st[p] === now.st[p])
                    continue;
                if (/^(border|outline).*Color$/.test(p) && it.st[p] === it.st.color && now.st[p] === now.st.color)
                    continue;
                diffs.push([CSS_NAME(p), it.st[p], now.st[p]]);
            }
            const keys = new Set([...Object.keys(it.pseudo), ...Object.keys(now.pseudo)]);
            for (const k of keys) {
                if ((it.pseudo[k] || "") !== (now.pseudo[k] || ""))
                    diffs.push([k.replace(/ ([a-zA-Z]+)$/, (_m, p) => " " + CSS_NAME(p)), it.pseudo[k] || "(无)", now.pseudo[k] || "(无)"]);
            }
            if (!diffs.length)
                continue;
            if (!rendered(el) && !diffs.some(d => d[0] === "display" || d[0] === "visibility"))
                continue;
            const sig = JSON.stringify(diffs);
            seen.set(el, sig);
            if (el.parentElement && seen.get(el.parentElement) === sig)
                continue;
            if (busy.has(el)) {
                busyCount++;
                continue;
            }
            changed.push({
                desc: describe(el),
                self: el === baseline.target,
                props: diffs.slice(0, 4).map(d => ({ prop: d[0], from: String(d[1]).slice(0, 60), to: String(d[2]).slice(0, 60) })),
            });
        }
        const scoped = new Set(baseline.items.map(i => i.el));
        let elsewhere = 0;
        for (const el of after)
            if (!scoped.has(el) && !busy.has(el) && rendered(el))
                elsewhere++;
        baseline = null;
        return { ok: true, changed: changed.slice(0, 6), more: Math.max(0, changed.length - 6),
            busy: busyCount, elsewhere };
    }
    function frameBoxes() {
        const out = [];
        document.querySelectorAll("iframe, frame").forEach((f, index) => {
            const r = f.getBoundingClientRect();
            const cs = getComputedStyle(f);
            const pl = parseFloat(cs.paddingLeft) || 0, pt = parseFloat(cs.paddingTop) || 0;
            const pr = parseFloat(cs.paddingRight) || 0, pb = parseFloat(cs.paddingBottom) || 0;
            out.push({ index, src: f.src || "", x: r.left + f.clientLeft + pl, y: r.top + f.clientTop + pt,
                w: f.clientWidth - pl - pr, h: f.clientHeight - pt - pb });
        });
        return { ok: true, frames: out, vw: innerWidth, vh: innerHeight };
    }
    function revealFrame(opts) {
        const f = document.querySelectorAll("iframe, frame")[opts && opts.index];
        if (!f)
            return { ok: false, error: "iframe 不在了" };
        f.scrollIntoView({ block: "nearest", inline: "nearest" });
        return { ok: true };
    }
    function rectOf(opts) {
        const r = resolve(opts && opts.ref);
        if (!r.ok)
            return r;
        const b = r.el.getBoundingClientRect();
        let l = Math.max(b.left, 0), t = Math.max(b.top, 0);
        let rr = Math.min(b.right, innerWidth), bb = Math.min(b.bottom, innerHeight);
        for (let a = r.el.parentElement; a && a !== document.documentElement; a = a.parentElement) {
            const cs = getComputedStyle(a);
            if (cs.overflowX === "visible" && cs.overflowY === "visible")
                continue;
            const ab = a.getBoundingClientRect();
            if (cs.overflowX !== "visible") {
                l = Math.max(l, ab.left + a.clientLeft);
                rr = Math.min(rr, ab.left + a.clientLeft + a.clientWidth);
            }
            if (cs.overflowY !== "visible") {
                t = Math.max(t, ab.top + a.clientTop);
                bb = Math.min(bb, ab.top + a.clientTop + a.clientHeight);
            }
        }
        return { ok: true, x: b.left, y: b.top, w: b.width, h: b.height, vw: innerWidth, vh: innerHeight,
            vis: { x: l, y: t, w: Math.max(0, rr - l), h: Math.max(0, bb - t) } };
    }
    const IMAGE_MAX_BYTES = 8 * 1024 * 1024;
    const imageJobs = new Map();
    let imageJobSeq = 0;
    function imageStart(opts) {
        const r = resolve(opts && opts.ref);
        if (!r.ok)
            return r;
        if (r.el.tagName !== "IMG")
            return { ok: false, notImage: true };
        const src = r.el.currentSrc || r.el.src;
        if (!src)
            return { ok: false, error: "这张图没有地址" };
        const id = String(++imageJobSeq);
        const job = { done: false };
        imageJobs.set(id, job);
        fetch(src, { credentials: "include", cache: "force-cache" })
            .then(res => { if (!res.ok)
            throw new Error("HTTP " + res.status); return res.blob(); })
            .then(blob => {
            if (blob.size > IMAGE_MAX_BYTES)
                throw new Error("图片太大（" + blob.size + " 字节）");
            return new Promise((done, fail) => {
                const fr = new FileReader();
                fr.onload = () => done(fr.result);
                fr.onerror = () => fail(fr.error || new Error("读不出来"));
                fr.readAsDataURL(blob);
            });
        })
            .then(url => { job.dataUrl = url; })
            .catch(e => { job.error = String((e && e.message) || e); })
            .finally(() => { job.done = true; });
        return { ok: true, job: id, src: String(src).slice(0, 300) };
    }
    function imagePoll(opts) {
        const id = String(opts && opts.job);
        const job = imageJobs.get(id);
        if (!job)
            return { ok: false, error: "没有这个取图任务" };
        if (!job.done)
            return { ok: true, done: false };
        imageJobs.delete(id);
        if (job.error)
            return { ok: false, error: job.error };
        return { ok: true, done: true, dataUrl: job.dataUrl };
    }
    function focusRef(opts) {
        const r = resolve(opts && opts.ref);
        if (!r.ok)
            return r;
        const bad = checkExpect(opts, r.el);
        if (bad)
            return bad;
        r.el.scrollIntoView({ block: "center", inline: "center" });
        if (r.el.focus)
            r.el.focus();
        return { ok: true };
    }
    function focusWindow() {
        window.focus();
        return { ok: true };
    }
    function focusInfo() {
        let a = document.activeElement;
        while (a && a.shadowRoot && a.shadowRoot.activeElement)
            a = a.shadowRoot.activeElement;
        if (!a || a === document.body || a === document.documentElement)
            return { ok: true, none: true };
        if (a.tagName === "IFRAME" || a.tagName === "FRAME")
            return { ok: true, iframe: true };
        return { ok: true, info: infoOf(a) };
    }
    const keyArrival = { key: null };
    window.addEventListener("keydown", e => { if (e.isTrusted)
        keyArrival.key = e.key; }, true);
    function keyWatch() { keyArrival.key = null; return { ok: true }; }
    function keyArrived() { return { ok: true, key: keyArrival.key }; }
    function reveal(opts) {
        const r = resolve(opts && opts.ref);
        if (!r.ok)
            return r;
        r.el.scrollIntoView({ block: "center", inline: "center" });
        return { ok: true };
    }
    function scrollableAncestor(el) {
        for (let n = el; n && n !== document.body && n !== document.documentElement; n = n.parentElement) {
            const cs = getComputedStyle(n);
            if (/(auto|scroll|overlay)/.test(cs.overflowY + " " + cs.overflowX)
                && (n.scrollHeight > n.clientHeight + 1 || n.scrollWidth > n.clientWidth + 1))
                return n;
        }
        return document.scrollingElement || document.documentElement;
    }
    function scrollTarget(opts) {
        if (opts && opts.ref) {
            const r = resolve(opts.ref);
            if (!r.ok)
                return r;
            return { ok: true, el: scrollableAncestor(r.el) };
        }
        return { ok: true, el: document.scrollingElement || document.documentElement };
    }
    function scrollMetrics(el) {
        return { x: el.scrollLeft, y: el.scrollTop,
            maxX: Math.max(0, el.scrollWidth - el.clientWidth),
            maxY: Math.max(0, el.scrollHeight - el.clientHeight) };
    }
    function scrollInfo(opts) {
        const t = scrollTarget(opts);
        if (!t.ok)
            return t;
        const el = t.el;
        const doc = el === document.scrollingElement || el === document.documentElement || el === document.body;
        if (!doc)
            el.scrollIntoView({ block: "nearest", inline: "nearest" });
        const r = doc ? { left: 0, top: 0, right: innerWidth, bottom: innerHeight }
            : el.getBoundingClientRect();
        const l = Math.max(r.left, 0), tp = Math.max(r.top, 0);
        const rr = Math.min(r.right, innerWidth), bb = Math.min(r.bottom, innerHeight);
        if (rr - l < 4 || bb - tp < 4)
            return { ok: false, error: "要滚的容器不在可见区域里" };
        let px = (l + rr) / 2, py = (tp + bb) / 2, clean = false;
        const tries = [[.5, .5], [.5, .8], [.5, .2], [.8, .5], [.2, .5], [.8, .8], [.2, .2]];
        for (let i = 0; i < 5; i++)
            for (let j = 0; j < 5; j++)
                tries.push([.1 + .2 * i, .1 + .2 * j]);
        for (const [fx, fy] of tries) {
            const x = l + (rr - l) * fx, y = tp + (bb - tp) * fy;
            const hit = hitAt(x, y);
            if (hit && scrollableAncestor(hit) === el) {
                px = x;
                py = y;
                clean = true;
                break;
            }
        }
        return { ok: true, doc, clean, ...scrollMetrics(el), px, py,
            cw: doc ? innerWidth : el.clientWidth, ch: doc ? innerHeight : el.clientHeight,
            vw: innerWidth, vh: innerHeight };
    }
    function scrollState(opts) {
        const t = scrollTarget(opts);
        if (!t.ok)
            return t;
        return { ok: true, ...scrollMetrics(t.el) };
    }
    function scrollByPx(opts) {
        const t = scrollTarget(opts);
        if (!t.ok)
            return t;
        t.el.scrollLeft += Number(opts.dx) || 0;
        t.el.scrollTop += Number(opts.dy) || 0;
        return { ok: true, ...scrollMetrics(t.el) };
    }
    function scrollSet(opts) {
        const t = scrollTarget(opts);
        if (!t.ok)
            return t;
        const el = t.el;
        if (opts && opts.dir === "top")
            el.scrollTop = 0;
        else
            el.scrollTop = el.scrollHeight;
        return { ok: true, ...scrollMetrics(el) };
    }
    const hoverArrival = { el: null, over: false };
    for (const t of ["pointerover", "mouseover", "pointerenter"])
        window.addEventListener(t, e => {
            const el = hoverArrival.el;
            if (!el || !e.isTrusted)
                return;
            if (within(e.target, el) || within(el, e.target))
                hoverArrival.over = true;
        }, true);
    function hoverWatch(opts) {
        const r = resolve(opts && opts.ref);
        if (!r.ok)
            return r;
        hoverArrival.el = r.el;
        hoverArrival.over = false;
        return { ok: true };
    }
    function hoverArrived() { return { ok: true, over: hoverArrival.over }; }
    function hasBox(el) {
        if (el.getClientRects().length)
            return true;
        return getComputedStyle(el).display === "contents" && Array.from(el.children).some(hasBox);
    }
    function hasRef(opts) {
        const r = resolve(opts && opts.ref);
        return { ok: true, present: !!(r.ok && visible(r.el) && hasBox(r.el)) };
    }
    window.__lx = {
        snapshot, find, click, type, act, readText, info, watchPrepare, watchSettling, watchBaseline,
        watchReport,
        reveal, pointOf, pointArrived, anchorOf, describeAt,
        frameBoxes, revealFrame, rectOf, focusRef, focusWindow, focusInfo, keyWatch, keyArrived,
        scrollInfo, scrollState, scrollSet, scrollByPx, hoverWatch, hoverArrived, hasRef,
        fillInfo, fill, imageStart, imagePoll,
        console: (opts) => { const out = consoleBuf.slice(); if (opts && opts.clear)
            consoleBuf.length = 0; return { ok: true, entries: out, url: location.href, docId }; },
        state: () => ({ ok: true, url: location.href, title: document.title, readyState: document.readyState, generation, docId }),
    };
    return "installed";
})();
