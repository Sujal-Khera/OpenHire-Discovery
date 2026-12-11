"""Universal DOM + ARIA form field extractor for Playwright Page and Frame."""

from __future__ import annotations

import hashlib
from typing import Any

from playwright.async_api import Frame, Page

from .models import FieldType, FormField

_EXTRACT_FIELDS_JS = r"""
() => {
  const results = [];
  const visited = new Set();

  function queryAllDeep(selector, root = document) {
    const out = [];
    const seen = new Set();
    function walk(node) {
      if (!node || !node.querySelectorAll) return;
      try {
        node.querySelectorAll(selector).forEach(el => {
          if (!seen.has(el)) { seen.add(el); out.push(el); }
        });
      } catch (_) {}
      const all = node.querySelectorAll("*");
      for (const el of all) {
        if (el.shadowRoot) walk(el.shadowRoot);
      }
    }
    walk(root);
    return out;
  }

  function getParentOrHost(el) {
    if (!el) return null;
    if (el.parentElement) return el.parentElement;
    const rn = el.getRootNode ? el.getRootNode() : null;
    return (rn && rn.host) ? rn.host : null;
  }

  function closestDeep(el, selector) {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (cur.matches && cur.matches(selector)) return cur;
      cur = getParentOrHost(cur);
    }
    return null;
  }

  function cleanText(raw) {
    if (!raw) return "";
    return String(raw).replace(/\s+/g, " ").trim();
  }

  function stripRequiredMarker(raw) {
    return cleanText(raw)
      .replace(/\s*\(\s*required\s*\)\s*$/i, "")
      .replace(/\s*[*✱]+\s*$/, "")
      .trim();
  }

  function hasRequiredMarker(raw) {
    if (!raw) return false;
    return /[*✱]|\(\s*required\s*\)/i.test(String(raw));
  }

  function isElementVisible(el) {
    if (!el || el.nodeType !== 1) return false;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (cur.hasAttribute("hidden")) return false;
      if (cur.getAttribute("aria-hidden") === "true") return false;
      const st = window.getComputedStyle(cur);
      if (st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity) === 0) {
        return false;
      }
      cur = getParentOrHost(cur);
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function isFileInputVisible(el) {
    if (isElementVisible(el)) return true;
    // Many ATS portals hide <input type="file"> visually inside a visible dropzone/label.
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl && isElementVisible(lbl)) return true;
    }
    const parentLabel = el.closest("label, .dropzone, [data-dropzone], .file-upload, .upload-box");
    if (parentLabel && isElementVisible(parentLabel)) return true;
    return false;
  }

  function buildCssSelector(el) {
    const inShadow = el.getRootNode && el.getRootNode() instanceof ShadowRoot;
    if (el.id && !inShadow) {
      const idSel = `#${CSS.escape(el.id)}`;
      try {
        if (document.querySelectorAll(idSel).length === 1) return idSel;
      } catch (_) {}
    }
    const tag = el.tagName.toLowerCase();
    const nameAttr = el.getAttribute("name");
    if (nameAttr && !inShadow) {
      const nameSel = `${tag}[name="${CSS.escape(nameAttr)}"]`;
      try {
        if (document.querySelectorAll(nameSel).length === 1) return nameSel;
      } catch (_) {}
    }
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.body && cur !== document.documentElement) {
      const rn = cur.getRootNode ? cur.getRootNode() : document;
      const curInShadow = rn instanceof ShadowRoot;
      let part = cur.tagName.toLowerCase();
      if (cur.id) {
        part = `#${CSS.escape(cur.id)}`;
        parts.unshift(part);
        if (!curInShadow) break;
        cur = rn.host;
        continue;
      }
      const parent = cur.parentElement;
      if (parent) {
        const siblings = Array.from(parent.children).filter(c => c.tagName === cur.tagName);
        if (siblings.length > 1) {
          const idx = siblings.indexOf(cur) + 1;
          part += `:nth-of-type(${idx})`;
        }
      }
      parts.unshift(part);
      cur = getParentOrHost(cur);
    }
    return parts.join(" ");
  }

  function extractLabelTextWithoutControls(container) {
    if (!container) return "";
    const clone = container.cloneNode(true);
    clone.querySelectorAll("input, select, textarea, button, [role='combobox'], [role='listbox'], .error, [role='alert']").forEach(n => n.remove());
    return cleanText(clone.textContent);
  }

  function resolveBaseLabelInfo(el) {
    const rootNode = (el.getRootNode && el.getRootNode().querySelectorAll) ? el.getRootNode() : document;
    // Priority 1: <label for="id"> in same root or document
    if (el.id) {
      const labels = Array.from(rootNode.querySelectorAll(`label[for="${CSS.escape(el.id)}"]`));
      if (labels.length > 0) {
        const raw = labels.map(l => extractLabelTextWithoutControls(l)).filter(Boolean).join(" ");
        if (raw) return { raw, label: stripRequiredMarker(raw) };
      }
    }
    // Priority 2: Enclosing <label>
    const encLabel = el.closest("label");
    if (encLabel) {
      const raw = extractLabelTextWithoutControls(encLabel);
      if (raw) return { raw, label: stripRequiredMarker(raw) };
    }
    // Priority 3: aria-labelledby
    const labelledBy = el.getAttribute("aria-labelledby");
    if (labelledBy) {
      const parts = labelledBy.split(/\s+/).map(id => {
        const node = (rootNode.getElementById ? rootNode.getElementById(id) : null) || document.getElementById(id);
        return node ? cleanText(node.textContent) : "";
      }).filter(Boolean);
      const raw = parts.join(" ");
      if (raw) return { raw, label: stripRequiredMarker(raw) };
    }
    // Priority 3b: Zoho Recruit Crux attribute [cx-prop-label] or Shadow Host label attribute
    const cruxHost = closestDeep(el, "[cx-prop-label], [data-test='sr-field']");
    if (cruxHost && cruxHost.hasAttribute("cx-prop-label")) {
      const cxLabel = cleanText(cruxHost.getAttribute("cx-prop-label"));
      if (cxLabel) {
        const mandatory = cruxHost.getAttribute("cx-prop-mandatory") === "true";
        const raw = mandatory ? `${cxLabel} *` : cxLabel;
        return { raw, label: stripRequiredMarker(raw) };
      }
    }
    // Priority 3c: Shadow DOM host label / sibling <label> inside shadowRoot
    const rn = el.getRootNode ? el.getRootNode() : null;
    if (rn instanceof ShadowRoot) {
      const sLabel = rn.querySelector("label, .label, [part='label']");
      if (sLabel && !sLabel.contains(el)) {
        const raw = cleanText(sLabel.textContent);
        if (raw) return { raw, label: stripRequiredMarker(raw) };
      }
      if (rn.host) {
        const hostLbl = cleanText(rn.host.getAttribute("label") || rn.host.getAttribute("aria-label") || "");
        if (hostLbl) {
          const reqHost = rn.host.hasAttribute("required") ? `${hostLbl} *` : hostLbl;
          return { raw: reqHost, label: stripRequiredMarker(reqHost) };
        }
      }
    }
    // Priority 4: aria-label
    const ariaLabel = cleanText(el.getAttribute("aria-label"));
    if (ariaLabel) return { raw: ariaLabel, label: stripRequiredMarker(ariaLabel) };

    // Priority 5: fieldset > legend
    const fieldset = el.closest("fieldset");
    if (fieldset) {
      const legend = fieldset.querySelector(":scope > legend");
      if (legend) {
        const raw = cleanText(legend.textContent);
        if (raw) return { raw, label: stripRequiredMarker(raw) };
      }
    }
    // Priority 6: Nearest preceding label / heading / Lever & Zoho label containers
    const group = el.closest(".field, .form-group, .form-field, [data-field], .question, .application-question, .custom-question, .ashby-application-form-field-entry, .crc-form-field, .rec-form-row") || el.parentElement;
    if (group) {
      const labelEl = group.querySelector(
        ":scope > label, :scope > .field-label, :scope > .form-label, :scope > [data-testid*='label'], :scope > h1, :scope > h2, :scope > h3, :scope > h4, :scope > legend, " +
        ".application-label .text, .application-label, .card-title, .zr-field-label, .crc-form-label, lyte-label"
      );
      if (labelEl && !labelEl.contains(el)) {
        const raw = cleanText(labelEl.textContent);
        if (raw) return { raw, label: stripRequiredMarker(raw) };
      }
    }
    let prev = el.previousElementSibling;
    while (prev) {
      if (/^(LABEL|H1|H2|H3|H4|H5|H6|P|SPAN|DIV)$/.test(prev.tagName)) {
        const raw = cleanText(prev.textContent);
        if (raw && raw.length <= 200) return { raw, label: stripRequiredMarker(raw) };
      }
      prev = prev.previousElementSibling;
    }
    // Priority 7: placeholder / name / id fallback
    const ph = cleanText(el.getAttribute("placeholder") || el.getAttribute("data-placeholder"));
    if (ph) return { raw: ph, label: stripRequiredMarker(ph) };
    const fallback = cleanText(el.getAttribute("name") || el.id || "");
    return { raw: fallback, label: stripRequiredMarker(fallback) };
  }

  function gatherSubControlHints(el) {
    const pieces = [
      el.getAttribute("aria-label") || "",
      el.getAttribute("placeholder") || "",
      el.getAttribute("data-placeholder") || "",
      el.getAttribute("name") || "",
      el.id || "",
      el.value || "",
    ];
    if (el.nextElementSibling && !el.nextElementSibling.querySelector("input, select, textarea")) {
      pieces.push(el.nextElementSibling.textContent || "");
    }
    if (el.previousElementSibling && !el.previousElementSibling.querySelector("input, select, textarea")) {
      pieces.push(el.previousElementSibling.textContent || "");
    }
    const subWrap = el.closest(".input-group, .unit-group, .sub-field, .col");
    if (subWrap) {
      subWrap.querySelectorAll(".input-group-text, .input-group-addon, .unit, span").forEach(sp => {
        if (!sp.querySelector("input, select, textarea")) {
          pieces.push(sp.textContent || "");
        }
      });
    }
    if (el.tagName === "SELECT") {
      Array.from(el.options).slice(0, 8).forEach(opt => pieces.push(opt.textContent || ""));
    }
    return cleanText(pieces.join(" ")).toLowerCase();
  }

  function resolveLabelInfo(el) {
    const base = resolveBaseLabelInfo(el);
    const tag = el.tagName;
    const rawType = (el.getAttribute("type") || "text").toLowerCase();
    if (tag === "INPUT" && ["radio", "checkbox", "file", "hidden", "submit", "button"].includes(rawType)) {
      return base;
    }
    const compoundGroup = el.closest(".field, .form-group, .form-field, [data-field], .question, .application-question, .custom-question");
    if (!compoundGroup) return base;
    const subControls = Array.from(
      compoundGroup.querySelectorAll("input:not([type='hidden']):not([type='radio']):not([type='checkbox']):not([type='file']), select, [role='combobox']")
    ).filter(c => isElementVisible(c));
    if (subControls.length < 2) return base;

    const parentLow = base.label.toLowerCase();
    const hints = gatherSubControlHints(el);

    if (/\bexperience\b/.test(parentLow) && !/\b(years?|months?)\b/.test(parentLow)) {
      if (/\bmonths?\b/.test(hints)) {
        return { raw: base.raw, label: `${base.label} - Months` };
      }
      if (/\byears?\b/.test(hints) || tag === "INPUT") {
        return { raw: base.raw, label: `${base.label} - Years` };
      }
    }

    if (/\b(salary|ctc|compensation|pay)\b/.test(parentLow) && !/\b(currency|amount|frequency)\b/.test(parentLow)) {
      if (/\b(currency|inr|usd|eur|gbp)\b/.test(hints)) {
        return { raw: base.raw, label: `${base.label} - Currency` };
      }
      if (/\b(annual|monthly|yearly|lpa|freq|frequency|period)\b/.test(hints)) {
        return { raw: base.raw, label: `${base.label} - Frequency` };
      }
      return { raw: base.raw, label: `${base.label} - Amount` };
    }

    return base;
  }

  function resolveOptionLabel(inputEl) {
    if (inputEl.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(inputEl.id)}"]`);
      if (lbl) {
        const txt = extractLabelTextWithoutControls(lbl);
        if (txt) return txt;
      }
    }
    const enc = inputEl.closest("label");
    if (enc) {
      const txt = extractLabelTextWithoutControls(enc);
      if (txt) return txt;
    }
    const aria = cleanText(inputEl.getAttribute("aria-label"));
    if (aria) return aria;
    return cleanText(inputEl.value || "");
  }

  function isRequiredElement(el, rawLabel) {
    if (el.required) return true;
    if (el.getAttribute("aria-required") === "true") return true;
    if (hasRequiredMarker(rawLabel)) return true;
    const rn = el.getRootNode ? el.getRootNode() : null;
    if (rn instanceof ShadowRoot && rn.host && (rn.host.hasAttribute("required") || rn.host.getAttribute("aria-required") === "true")) {
      return true;
    }
    if (closestDeep(el, "[cx-prop-mandatory='true']")) return true;
    const group = closestDeep(el, ".field, .form-group, .form-field, fieldset, .application-question, .custom-question, .application-field, .ashby-application-form-field-entry");
    if (group) {
      const reqEl = group.querySelector(".required, [aria-required='true']");
      if (reqEl && (reqEl === el || /[*✱]/.test(reqEl.textContent || ""))) return true;
    }
    return false;
  }

  // 1. Radio groups
  const radios = queryAllDeep("input[type='radio']");
  const radioGroups = new Map();
  radios.forEach((radio, idx) => {
    const groupContainer = radio.closest("[role='radiogroup'], fieldset");
    const key = radio.name ? `name:${radio.name}` : (groupContainer ? `container:${buildCssSelector(groupContainer)}` : `anon:${idx}`);
    if (!radioGroups.has(key)) radioGroups.set(key, []);
    radioGroups.get(key).push(radio);
  });

  for (const [, groupRadios] of radioGroups.entries()) {
    const visibleRadios = groupRadios.filter(r => isElementVisible(r) || (r.closest("label") && isElementVisible(r.closest("label"))));
    if (visibleRadios.length === 0) continue;
    visibleRadios.forEach(r => visited.add(r));

    const first = visibleRadios[0];
    const container = first.closest("[role='radiogroup'], fieldset, .field, .form-group, .form-field") || first.parentElement;
    let groupLabelInfo = { raw: "", label: "" };
    if (first.closest("[role='radiogroup']")) {
      groupLabelInfo = resolveLabelInfo(first.closest("[role='radiogroup']"));
    } else if (first.closest("fieldset")) {
      const legend = first.closest("fieldset").querySelector(":scope > legend");
      if (legend) {
        const raw = cleanText(legend.textContent);
        groupLabelInfo = { raw, label: stripRequiredMarker(raw) };
      }
    }
    if (!groupLabelInfo.label && container) {
      const lbl = container.querySelector(":scope > label, :scope > .field-label, :scope > .form-label, :scope > legend");
      if (lbl && !visibleRadios.some(r => lbl.contains(r))) {
        const raw = cleanText(lbl.textContent);
        groupLabelInfo = { raw, label: stripRequiredMarker(raw) };
      }
    }
    if (!groupLabelInfo.label) {
      const raw = cleanText(first.name || "Radio Group");
      groupLabelInfo = { raw, label: stripRequiredMarker(raw) };
    }

    const options = visibleRadios.map(resolveOptionLabel);
    const checkedRadio = visibleRadios.find(r => r.checked);
    const currentValue = checkedRadio ? resolveOptionLabel(checkedRadio) : null;
    const req = visibleRadios.some(r => isRequiredElement(r, groupLabelInfo.raw)) ||
                (first.closest("[role='radiogroup']")?.getAttribute("aria-required") === "true");
    const selector = first.name
      ? `input[type="radio"][name="${CSS.escape(first.name)}"]`
      : buildCssSelector(container || first);

    results.push({
      selector,
      label: groupLabelInfo.label,
      field_type: "radio_group",
      required: req,
      current_value: currentValue,
      options,
      is_visible: true,
      placeholder: null,
      name: first.name || null,
    });
  }

  // 1b. Button-based Yes/No or ARIA radiogroup button pairs (e.g., Ashby)
  const btnGroupContainers = Array.from(
    document.querySelectorAll("[role='radiogroup'], .ashby-yesno-group, [data-yesno-group], .yesno-buttons, .field, .form-group, .form-field, .ashby-application-form-field-entry")
  );
  for (const container of btnGroupContainers) {
    if (visited.has(container) || !isElementVisible(container)) continue;
    const btns = Array.from(container.querySelectorAll("button[type='button'], button:not([type]), [role='radio']")).filter(
      b => isElementVisible(b) && !visited.has(b) && b.getAttribute("type") !== "submit" && !b.closest("[role='listbox']")
    );
    if (btns.length < 2 || btns.length > 6) continue;
    // Skip if container is primarily a standard input/select/combobox wrapper
    if (container.querySelector("input:not([type='hidden']), select, textarea, [role='combobox']")) continue;

    const isExplicitRadio = container.getAttribute("role") === "radiogroup" ||
      container.matches(".ashby-yesno-group, [data-yesno-group], .yesno-buttons") ||
      btns.every(b => b.getAttribute("role") === "radio" || b.hasAttribute("aria-checked") || b.hasAttribute("aria-pressed"));
    const btnTexts = btns.map(b => cleanText(b.textContent)).filter(Boolean);
    const looksLikeYesNo = btnTexts.length === 2 && btnTexts.some(t => /^yes$/i.test(t)) && btnTexts.some(t => /^no$/i.test(t));
    if (!isExplicitRadio && !looksLikeYesNo) continue;

    btns.forEach(b => visited.add(b));
    visited.add(container);

    let groupLabelInfo = resolveLabelInfo(container);
    if (!groupLabelInfo.label || btns.some(b => cleanText(b.textContent) === groupLabelInfo.label)) {
      const lbl = container.querySelector(":scope > label, :scope > .field-label, :scope > .form-label, :scope > .application-label, :scope > legend");
      if (lbl && !btns.some(b => lbl.contains(b))) {
        const raw = cleanText(lbl.textContent);
        groupLabelInfo = { raw, label: stripRequiredMarker(raw) };
      }
    }
    const selectedBtn = btns.find(b =>
      b.getAttribute("aria-checked") === "true" ||
      b.getAttribute("aria-pressed") === "true" ||
      b.getAttribute("data-selected") === "true" ||
      b.classList.contains("selected") ||
      b.classList.contains("active")
    );
    const req = isRequiredElement(container, groupLabelInfo.raw) ||
      container.getAttribute("aria-required") === "true";

    results.push({
      selector: buildCssSelector(container),
      label: groupLabelInfo.label || "Option Group",
      field_type: "radio_group",
      required: req,
      current_value: selectedBtn ? cleanText(selectedBtn.textContent) : null,
      options: btnTexts,
      is_visible: true,
      placeholder: null,
      name: container.getAttribute("data-name") || null,
    });
  }

  // 2. Checkboxes (group vs single)
  const checkboxes = queryAllDeep("input[type='checkbox']").filter(
    cb => isElementVisible(cb) || (cb.closest("label") && isElementVisible(cb.closest("label")))
  );
  const cbBuckets = new Map();
  checkboxes.forEach((cb, idx) => {
    const groupEl = cb.closest("[role='group'], fieldset");
    let key = `single:${idx}`;
    if (cb.name) {
      const sameName = checkboxes.filter(other => other.name === cb.name);
      if (sameName.length > 1) key = `name:${cb.name}`;
      else if (groupEl && checkboxes.filter(other => groupEl.contains(other)).length > 1) {
        key = `group:${buildCssSelector(groupEl)}`;
      }
    } else if (groupEl && checkboxes.filter(other => groupEl.contains(other)).length > 1) {
      key = `group:${buildCssSelector(groupEl)}`;
    }
    if (!cbBuckets.has(key)) cbBuckets.set(key, []);
    cbBuckets.get(key).push(cb);
  });

  for (const [, bucket] of cbBuckets.entries()) {
    bucket.forEach(cb => visited.add(cb));
    if (bucket.length === 1) {
      const cb = bucket[0];
      const info = resolveLabelInfo(cb);
      const optLabel = resolveOptionLabel(cb) || info.label;
      results.push({
        selector: buildCssSelector(cb),
        label: info.label || optLabel,
        field_type: "checkbox_single",
        required: isRequiredElement(cb, info.raw),
        current_value: Boolean(cb.checked),
        options: optLabel ? [optLabel] : [],
        is_visible: true,
        placeholder: null,
        name: cb.name || null,
      });
    } else {
      const first = bucket[0];
      const container = first.closest("[role='group'], fieldset, .field, .form-group") || first.parentElement;
      let groupLabelInfo = { raw: "", label: "" };
      if (first.closest("fieldset")) {
        const legend = first.closest("fieldset").querySelector(":scope > legend");
        if (legend) {
          const raw = cleanText(legend.textContent);
          groupLabelInfo = { raw, label: stripRequiredMarker(raw) };
        }
      } else if (first.closest("[role='group']")) {
        groupLabelInfo = resolveLabelInfo(first.closest("[role='group']"));
      }
      if (!groupLabelInfo.label && container) {
        const lbl = container.querySelector(":scope > label, :scope > .field-label, :scope > .form-label");
        if (lbl && !bucket.some(c => lbl.contains(c))) {
          const raw = cleanText(lbl.textContent);
          groupLabelInfo = { raw, label: stripRequiredMarker(raw) };
        }
      }
      const options = bucket.map(resolveOptionLabel);
      const checked = bucket.filter(c => c.checked).map(resolveOptionLabel);
      const req = bucket.some(c => isRequiredElement(c, groupLabelInfo.raw));
      const selector = first.name
        ? `input[type="checkbox"][name="${CSS.escape(first.name)}"]`
        : buildCssSelector(container || first);
      results.push({
        selector,
        label: groupLabelInfo.label || cleanText(first.name || "Checkbox Group"),
        field_type: "checkbox_group",
        required: req,
        current_value: checked.length > 0 ? checked : null,
        options,
        is_visible: true,
        placeholder: null,
        name: first.name || null,
      });
    }
  }

  // 3. Custom Comboboxes ([role="combobox"], [aria-haspopup="listbox"], React-Select, Zoho lyte-dropdown)
  const comboboxCandidates = queryAllDeep("[role='combobox'], [aria-haspopup='listbox'], .select__control, lyte-dropdown");
  for (const el of comboboxCandidates) {
    if (visited.has(el)) continue;
    if (el.tagName === "SELECT") continue;
    if (!isElementVisible(el)) continue;

    // Avoid duplicating .select__control / lyte-dropdown + inner input[role="combobox"]
    const wrapper = el.closest("lyte-dropdown, .select__control, [class*='select__control'], [data-combobox-wrapper]") || el;
    const innerCombo = wrapper.querySelector("input[role='combobox'], [role='combobox'], .lyteDropButton");
    const triggerEl = (el.classList.contains("select__control") || el.tagName === "LYTE-DROPDOWN") && innerCombo ? innerCombo : el;
    if (visited.has(triggerEl) || visited.has(wrapper)) continue;

    visited.add(el);
    visited.add(wrapper);
    visited.add(triggerEl);
    wrapper.querySelectorAll("input, [role='combobox'], .lyteDropButton").forEach(inp => visited.add(inp));
    const outerContainer = wrapper.closest("[class*='select-container'], [data-combobox], .combobox-wrapper, .field, .form-group, [cx-prop-label]");
    if (outerContainer) {
      outerContainer.querySelectorAll("input[type='hidden']").forEach(h => visited.add(h));
    }

    const info = resolveLabelInfo(triggerEl);
    const placeholder = cleanText(
      triggerEl.getAttribute("placeholder") ||
      triggerEl.getAttribute("data-placeholder") ||
      wrapper.querySelector(".select__placeholder, [class*='placeholder']")?.textContent ||
      ""
    );

    let currentValue = null;
    const singleValEl = (outerContainer || wrapper).querySelector(".select__single-value, [class*='singleValue'], [data-selected-value]");
    if (singleValEl) {
      const txt = cleanText(singleValEl.textContent);
      if (txt && txt !== placeholder) currentValue = txt;
    } else if (triggerEl.tagName === "INPUT") {
      const val = cleanText(triggerEl.value);
      if (val && val !== placeholder) currentValue = val;
    } else {
      const valAttr = cleanText(triggerEl.getAttribute("data-value") || "");
      const txt = cleanText(triggerEl.textContent);
      const picked = valAttr || txt;
      if (picked && picked !== placeholder && !/^(select|choose)\b/i.test(picked)) {
        currentValue = picked;
      }
    }

    const options = [];
    const listboxId = triggerEl.getAttribute("aria-controls") || triggerEl.getAttribute("aria-owns");
    if (listboxId) {
      const lb = document.getElementById(listboxId);
      if (lb) {
        lb.querySelectorAll("[role='option'], li, .select__option").forEach(opt => {
          const t = cleanText(opt.textContent);
          if (t) options.push(t);
        });
      }
    }
    if (options.length === 0 && outerContainer) {
      outerContainer.querySelectorAll("[role='option'], .select__option").forEach(opt => {
        const t = cleanText(opt.textContent);
        if (t && !options.includes(t)) options.push(t);
      });
    }

    results.push({
      selector: buildCssSelector(triggerEl),
      label: info.label,
      field_type: "combobox_custom",
      required: isRequiredElement(triggerEl, info.raw) || isRequiredElement(wrapper, info.raw),
      current_value: currentValue,
      options,
      is_visible: true,
      placeholder: placeholder || null,
      name: triggerEl.getAttribute("name") || null,
    });
  }

  // 4. Native <select>, <textarea>, and <input>
  const controls = queryAllDeep("select, textarea, input");
  for (const el of controls) {
    if (visited.has(el)) continue;
    const tag = el.tagName.toLowerCase();
    const rawType = (el.getAttribute("type") || "text").toLowerCase();

    if (tag === "input" && ["hidden", "submit", "button", "reset", "image", "radio", "checkbox"].includes(rawType)) {
      continue;
    }
    if (el.disabled || el.getAttribute("aria-disabled") === "true") {
      continue;
    }

    const visible = tag === "input" && rawType === "file" ? isFileInputVisible(el) : isElementVisible(el);
    if (!visible) continue;

    const info = resolveLabelInfo(el);
    const placeholder = cleanText(el.getAttribute("placeholder") || "") || null;
    const dateFormatAttr = cleanText(el.getAttribute("data-format") || el.getAttribute("data-date-format") || "") || null;
    const isDatepicker = (
      rawType === "date" ||
      (tag === "input" && rawType === "text" && (
        el.matches("[data-datepicker], .mat-datepicker-input, .flatpickr-input, [ngbdatepicker], [data-date-format], [data-format]") ||
        Boolean(el.closest("lyte-datepicker, .datepicker, .react-datepicker-wrapper, .p-calendar, [data-datepicker-wrapper]")) ||
        Boolean(placeholder && /^(dd|mm|yyyy)[\/\-.](dd|mm|yyyy)[\/\-.](dd|mm|yyyy)$|^dd\s+mmm\s+yyyy$/i.test(placeholder)) ||
        /\b(date\s*of\s*birth|dob|birth\s*date|start\s*date|graduation\s*date|joining\s*date|available\s*date)\b/i.test(info.label)
      ))
    );

    if (el.readOnly && tag !== "select" && !isDatepicker) {
      continue;
    }

    visited.add(el);
    const required = isRequiredElement(el, info.raw);
    const nameAttr = el.getAttribute("name") || null;

    if (tag === "select") {
      const opts = [];
      let currentVal = null;
      const allOpts = Array.from(el.options);
      for (const opt of allOpts) {
        const txt = cleanText(opt.textContent);
        const isPlaceholderOpt = opt.value === "" && (opt.disabled || /^(select|choose|--)/i.test(txt));
        if (!isPlaceholderOpt && txt) {
          opts.push(txt);
        }
      }
      if (el.selectedIndex >= 0) {
        const selOpt = el.options[el.selectedIndex];
        const selTxt = cleanText(selOpt?.textContent || "");
        if (selOpt && !(selOpt.value === "" && (selOpt.disabled || /^(select|choose|--)/i.test(selTxt)))) {
          currentVal = selTxt || selOpt.value || null;
        }
      }
      results.push({
        selector: buildCssSelector(el),
        label: info.label,
        field_type: "select_native",
        required,
        current_value: currentVal,
        options: opts,
        is_visible: true,
        placeholder,
        name: nameAttr,
      });
      continue;
    }

    if (tag === "textarea") {
      results.push({
        selector: buildCssSelector(el),
        label: info.label,
        field_type: "textarea",
        required,
        current_value: cleanText(el.value) || null,
        options: [],
        is_visible: true,
        placeholder,
        name: nameAttr,
      });
      continue;
    }

    // <input>
    let fieldType = "text";
    if (["email", "tel", "number", "url", "date", "file"].includes(rawType)) {
      fieldType = rawType;
    } else if (isDatepicker) {
      fieldType = "date";
    }
    let currentValue = null;
    if (fieldType === "file") {
      const files = el.files ? Array.from(el.files).map(f => f.name) : [];
      currentValue = files.length > 0 ? files.join(", ") : (el.getAttribute("data-uploaded-file") || null);
    } else {
      currentValue = cleanText(el.value) || null;
    }

    results.push({
      selector: buildCssSelector(el),
      label: info.label,
      field_type: fieldType,
      required,
      current_value: currentValue,
      options: [],
      is_visible: true,
      placeholder,
      name: nameAttr,
      is_readonly: Boolean(el.readOnly),
      date_format: dateFormatAttr,
      raw_input_type: rawType,
    });
  }

  return results;
}
"""


def _make_field_id(selector: str, label: str, field_type: str, index: int) -> str:
    digest = hashlib.sha1(f"{field_type}:{selector}:{label}:{index}".encode("utf-8")).hexdigest()[:10]
    return f"fld_{digest}"


async def extract_form_fields(target: Page | Frame) -> list[FormField]:
    """Extract normalized visible ``FormField`` objects from any Playwright Page or Frame."""
    raw_items: list[dict[str, Any]] = await target.evaluate(_EXTRACT_FIELDS_JS)
    fields: list[FormField] = []
    for idx, item in enumerate(raw_items):
        ftype = FieldType(str(item["field_type"]))
        selector = str(item["selector"])
        label = str(item.get("label") or "").strip() or selector
        fields.append(
            FormField(
                field_id=_make_field_id(selector, label, ftype.value, idx),
                selector=selector,
                label=label,
                field_type=ftype,
                required=bool(item.get("required", False)),
                current_value=item.get("current_value"),
                options=[str(o) for o in (item.get("options") or [])],
                is_visible=bool(item.get("is_visible", True)),
                placeholder=item.get("placeholder"),
                name=item.get("name"),
                is_readonly=bool(item.get("is_readonly", False)),
                date_format=item.get("date_format"),
                raw_input_type=item.get("raw_input_type"),
            )
        )
    return fields
