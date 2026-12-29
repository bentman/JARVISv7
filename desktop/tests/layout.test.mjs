import { test } from "node:test";
import { strict as assert } from "node:assert";
import { createAdvancedPanelCoordinator } from "../src/components/advanced-panel.js";
import { index, style } from "./support.mjs";

test("desktop markup and styles must follow the design token contract", async () => {
  const tokenStart = "/* JARVIS_V7_TOKENS_START */";
  const tokenEnd = "/* JARVIS_V7_TOKENS_END */";
  assert.equal(style.split("JARVIS_V7_TOKENS_START").length - 1, 1);
  assert.equal(style.split("JARVIS_V7_TOKENS_END").length - 1, 1);
  assert.ok(style.indexOf(tokenStart) < style.indexOf(tokenEnd));
  const outsideTokens = style.slice(0, style.indexOf(tokenStart)) + style.slice(style.indexOf(tokenEnd) + tokenEnd.length);
  assert.doesNotMatch(outsideTokens, /#[0-9a-fA-F]{3,8}\b/);
  for (const rawColorFunction of ["rgb(", "rgba(", "hsl(", "hsla("]) {
    assert.ok(!outsideTokens.includes(rawColorFunction), `raw color function outside token section: ${rawColorFunction}`);
  }
  assert.ok(!index.includes(" style="), "desktop markup must not use inline styles");
  assert.match(style, /\[hidden\]\s*{\s*display:\s*none\s*!important;/, "styled controls must stay hidden when the shell hides them");
  const defined = new Set([...style.matchAll(/(--[\w-]+)\s*:/g)].map((match) => match[1]));
  const undefinedTokens = [...new Set([...style.matchAll(/var\((--[\w-]+)/g)].map((match) => match[1]))].filter((name) => !defined.has(name));
  assert.deepEqual(undefinedTokens, [], "every token a rule reads must be defined");
  const rawSizes = [...outsideTokens.matchAll(/font-size:\s*([^;]+);/g)].map((match) => match[1]).filter((value) => !value.startsWith("var(--text-"));
  assert.deepEqual(rawSizes, [], "type sizes outside the token section must come from the scale");

  const tokenBlock = style.slice(style.indexOf(tokenStart), style.indexOf(tokenEnd) + tokenEnd.length);
  const rootFontPx = Number(tokenBlock.match(/font-size:\s*([\d.]+)px/)?.[1] || 16);
  const tokenValues = new Map([...tokenBlock.matchAll(/(--(?:text|compact)-[\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]));
  const resolvePx = (expr, seen = new Set()) => {
    const trimmed = expr.trim();
    const alias = trimmed.match(/^var\((--[\w-]+)\)$/);
    if (alias) {
      assert.ok(!seen.has(alias[1]), `circular font token: ${alias[1]}`);
      seen.add(alias[1]);
      return resolvePx(tokenValues.get(alias[1]) || "", seen);
    }
    const calc = trimmed.match(/^calc\(\s*(.+?)\s*([+-])\s*([\d.]+)rem\s*\)$/);
    if (calc) {
      const base = resolvePx(calc[1], seen);
      const delta = Number(calc[3]) * rootFontPx;
      return calc[2] === "+" ? base + delta : base - delta;
    }
    const rem = trimmed.match(/^([\d.]+)rem$/);
    if (rem) return Number(rem[1]) * rootFontPx;
    const px = trimmed.match(/^([\d.]+)px$/);
    if (px) return Number(px[1]);
    assert.fail(`unrecognized font-size token expression: ${expr}`);
  };
  for (const name of ["--text-xs", "--compact-xs"]) {
    assert.ok(resolvePx(tokenValues.get(name)) >= 12, `${name} must compute to at least 12px`);
  }
});

test("every advanced-control category must be registered, including Agents and Models", async () => {
  const panelEvents = [];
  let dismissals = 0;
  function advancedCategory(id, openInitially = false) {
    let open = openInitially;
    return {
      id,
      isOpen: () => open,
      open: async () => {
        panelEvents.push(`open-${id}`);
        open = true;
      },
      close: () => {
        panelEvents.push(`close-${id}`);
        open = false;
      },
    };
  }
  const advancedCategories = [
    advancedCategory("models"),
    advancedCategory("settings", true),
    advancedCategory("actions"),
    advancedCategory("extensions"),
    advancedCategory("agents"),
  ];
  const coordinator = createAdvancedPanelCoordinator({
    categories: advancedCategories,
    dismiss: () => {
      dismissals += 1;
      coordinator.closeActive();
    },
  });
  assert.deepEqual(
    coordinator.categoryIds(),
    ["models", "settings", "actions", "extensions", "agents"],
    "every advanced-control category must be registered, including Agents and Models",
  );
  assert.equal(coordinator.activeCategoryId(), "settings", "the rail must report which category is showing");

  await coordinator.openCategory("actions");
  assert.deepEqual(panelEvents, ["close-settings", "open-actions"], "opening actions must deterministically close settings first");
  assert.equal(coordinator.activeCategoryId(), "actions");
  panelEvents.length = 0;

  await coordinator.openCategory("agents");
  assert.deepEqual(panelEvents, ["close-actions", "open-agents"], "a rail is single-select, so switching must close the previous category");
  panelEvents.length = 0;

  await coordinator.openCategory("agents");
  assert.deepEqual(panelEvents, [], "re-selecting the showing category must not remount it");
  await coordinator.openCategory("nonexistent");
  assert.deepEqual(panelEvents, [], "an unknown category must be ignored rather than closing the surface");

  coordinator.requestClose();
  assert.deepEqual(panelEvents, ["close-agents"], "dismissal must close whichever category is showing");
  assert.equal(dismissals, 1);
  assert.equal(coordinator.activeCategoryId(), "", "nothing may stay mounted after dismissal");
  panelEvents.length = 0;

  coordinator.requestClose();
  assert.deepEqual(panelEvents, [], "dismissing an already-dismissed surface must be a no-op");
});

test("A category's own Close button reports through onClose, which asks the host to dismiss. That report must...", async () => {
  // A category's own Close button reports through onClose, which asks the host to dismiss. That
  // report must not re-enter as a second dismissal, and it must not fire during a rail switch.
  const reentrantEvents = [];
  let reentrantDismissals = 0;
  const reentrant = [];
  function reentrantCategory(id, openInitially = false) {
    let open = openInitially;
    return {
      id,
      isOpen: () => open,
      open: async () => {
        reentrantEvents.push(`open-${id}`);
        open = true;
      },
      close: () => {
        reentrantEvents.push(`close-${id}`);
        open = false;
        reentrantCoordinator.requestClose();
      },
    };
  }
  reentrant.push(reentrantCategory("actions", true), reentrantCategory("agents"));
  const reentrantCoordinator = createAdvancedPanelCoordinator({
    categories: reentrant,
    dismiss: () => {
      reentrantDismissals += 1;
      reentrantCoordinator.closeActive();
    },
  });
  await reentrantCoordinator.openCategory("agents");
  assert.deepEqual(reentrantEvents, ["close-actions", "open-agents"], "a category switch must not dismiss the whole surface");
  assert.equal(reentrantDismissals, 0, "closing a category to switch rails is not a dismissal");
  reentrantEvents.length = 0;
  reentrantCoordinator.closeActive();
  assert.deepEqual(reentrantEvents, ["close-agents"], "teardown must close each category exactly once");
  assert.equal(reentrantDismissals, 0, "an onClose report during teardown must not re-enter as a new dismissal");
});
