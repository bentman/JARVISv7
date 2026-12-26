import { test } from "node:test";
import { strict as assert } from "node:assert";
import { clearRestartRequired, markRestartRequired, restartRequiredScopes, restartScopeDisables, closeSettings, openSettings } from "../src/components/settings-panel.js";
import { createAppearanceControls } from "../src/components/appearance-controls.js";
import { createModelExplorer } from "../src/components/model-explorer.js";
import { style, createElement, findElements } from "./support.mjs";

test("appearance controls must render font, density, and accent selectors", async () => {
  const previousDocument = globalThis.document;
  globalThis.document = { createElement };
  try {
    // appearance-controls.js tests
    const section = createAppearanceControls();
    assert.ok(String(section.className).includes("appearance-panel"), "appearance panel must have correct class");
    const selects = findElements(section, (n) => n.tagName === "select");
    assert.equal(selects.length, 3, "must render Font, Density, and Accent selectors");
    const labels = findElements(section, (n) => n.tagName === "label");
    assert.ok(labels[0].children[0].textContent.includes("Font"), "must render Font label");
    assert.ok(labels[1].children[0].textContent.includes("Density"), "must render Density label");
    assert.ok(labels[2].children[0].textContent.includes("Accent"), "must render Accent label");
    
    let propertySet = false;
    const previousDocumentElement = globalThis.document.documentElement;
    globalThis.document.documentElement = {
      style: { setProperty: () => { propertySet = true; } }
    };
    
    selects[0].listeners.change();
    assert.ok(propertySet, "appearance change must update documentElement styles");
    
    globalThis.document.documentElement = previousDocumentElement;
  } finally {
    globalThis.document = previousDocument;
  }
});

test("a restart-required mark must disable only its own scope until cleared", async () => {
  clearRestartRequired();
  markRestartRequired("model");
  markRestartRequired("model");
  assert.deepEqual(restartRequiredScopes(), ["model"]);
  assert.equal(restartScopeDisables(restartRequiredScopes(), "model"), true);
  assert.equal(restartScopeDisables(restartRequiredScopes(), "operator"), false);
  clearRestartRequired();
  assert.deepEqual(restartRequiredScopes(), []);
});

test("operator settings must render sections, choices, and advanced fields from backend metadata", async () => {
  const previousDocument = globalThis.document;
  // Browsers report upper-case tag names, and the settings panel branches on that.
  globalThis.document = { createElement: (tag) => Object.assign(createElement(tag), { tagName: tag.toUpperCase() }) };
  try {
    const container = createElement("div");
    await openSettings(container, {
      getOperatorConfig: async () => ({ fields: [
        { key: "USE_DDGS", section: "Search", value: "false", options: ["true", "false"], editable: true },
        { key: "SEARCH_TIMEOUT_S", section: "Search", value: "20", advanced: true, editable: true },
      ] }),
    });
    const headings = findElements(container, (node) => node.tagName === "H3").map((node) => node.textContent);
    assert.ok(headings.includes("Search"), "fields must be grouped under their backend section");
    const select = findElements(container, (node) => node.tagName === "SELECT" && node.name === "USE_DDGS")[0];
    assert.deepEqual(select.children.map((option) => option.value), ["true", "false"], "choices must come from backend options");
    assert.equal(select.value, "false");
    assert.equal(select.dataset.draftKey, "setting:USE_DDGS", "an unsaved edit must survive a re-render");
    const advanced = findElements(container, (node) => node.tagName === "DETAILS")[0];
    assert.ok(findElements(advanced, (node) => node.name === "SEARCH_TIMEOUT_S").length === 1, "advanced fields must sit behind a disclosure");
    closeSettings();
  } finally {
    globalThis.document = previousDocument;
  }
});

test("the stored-key encryption key must be rotated only after the operator confirms", async () => {
  const previousDocument = globalThis.document;
  globalThis.document = { createElement };
  try {
    let rotations = 0;
    let agreed = false;
    const explorer = createModelExplorer(
      {},
      { rotateSecretStoreKey: async () => { rotations += 1; } },
      { running: () => false, start: () => {} },
      { confirm: async () => agreed },
    );
    const [rotate] = findElements(explorer.node, (n) => n.tagName === "button" && n.textContent === "Rotate encryption key");
    await rotate.listeners.click();
    assert.equal(rotations, 0, "declining must leave the key alone");
    agreed = true;
    await rotate.listeners.click();
    assert.equal(rotations, 1);
  } finally {
    globalThis.document = previousDocument;
  }
});
