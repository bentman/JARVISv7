# Main window UX pass

## Context

The main window gives diagnostics the same weight as the conversation. Both sidebars show raw telemetry, Turn Status shows ten all-caps states at once, and lifecycle lines mix with real turns. Some controls also fail in normal use:

- Ctrl+Space is ignored while the text box has focus, and the app focuses it at startup and after every message.
- Status polling rebuilds the voice and mode `<select>` options about every 3 s, even when nothing changed, which can disrupt an open dropdown.

Outcome: the conversation leads, the current state reads at a glance, healthy status is quiet, and problems explain themselves.

Decisions made: main window only; keep the three columns and simplify; refine the current dark look. No backend, Tauri, dependency or font changes. Advanced Controls changes only through shared styles.

## Design

- **Colour:** keep the existing tokens. Cyan is for primary actions and focus; green, amber and red are for state only. A plain "No" or "Stopped" is neutral, not red.
- **Type:** keep Segoe UI. Labels become sentence case with no tracking. Mono is only for raw diagnostics and identifiers.
- **Surfaces:** the conversation is the brightest, least boxed area. Sidebars lose nested cards and use spacing plus single dividers.
- **One focal element:** the turn status in the header. Everything else stays quiet.

```
JARVISv7      Thinking   [Listen|Transcribe|Think|Act|Respond|Speak]   System: Ready
--------------------------------------------------------------------------
Backend  Restart  | Conversation                      | Personality  [v]
Readiness         |  You       ...                    | Voice        [v]
 ok Language model|  JARVIS    ...                    | Mode         [v]
 !  Speech to text|  Thinking...        [New messages]|  > Voice details
    model missing |-----------------------------------| Wake      [Stop]
Services          | [Message JARVIS...        ]       |  Listening
[Advanced Controls| [Talk] status            [Send]   |  > Wake details
                  | > Diagnostics                     |
```

## Changes

### 1. Turn status and system state
`components/desktop-state.js`, `style.css`
- Show the current state as one prominent sentence-case word (Ready, Listening, Transcribing, Thinking, Acting, Responding, Speaking) beside a six-step track that highlights the current step.
- Interrupted, Recovering and Failed replace the word in amber or red. They are not steps on the track.
- Keep `.turn-status-label`, `data-label` and `.active` for the steps. Announce the word through `role="status"`.
- The System State card always opens Diagnostics. Today it does nothing when the state is Ready.

### 2. Composer
`index.html`, `main.js`, `components/resident-voice.js`, `style.css`
- `#text-input` becomes a textarea that grows to about six lines (`field-sizing: content` with a max height). Enter sends, Shift+Enter adds a line, and Enter during IME composition does nothing.
- Up and Down recall prompts only from the first and last line, so multi-line editing works.
- Talk and Send share one row inside `#text-form`. Send is the primary button and Talk is secondary until recording.
- Button text becomes Talk, Listening…, Working…. `#voice-status` uses plain wording instead of "PTT listening".
- Ctrl+Space works while typing and keeps the draft. It is ignored when a dialog is open or Talk is disabled. The hint is visible next to Talk.
- Approval shortcuts stay blocked while typing; that is an existing tested safeguard. The approval card shows its shortcut hints.

### 3. Conversation
`components/conversation.js`, `main.js`, `style.css`
- Presence ("Understood.", "Listening.") becomes one temporary line at the end of the log. It is replaced as the state changes and removed on reply, failure or idle, for text and voice.
- Remove the two startup system lines. System State and the Personality selector already show both facts. Shorten the personality-switch line to "Personality changed to X. It applies from your next message."
- Empty log: a short prompt to type or press Talk, plus the wake option only when wake is actually listening.
- Separate speakers by alignment and surface rather than coloured left borders, and cap line length near 75 characters. Approval cards keep a strong amber treatment.
- Sending always scrolls to the end. If the operator has scrolled up, show a "New messages" button instead of moving them.

### 4. Errors
`index.html`, `main.js`, `style.css`
- Add a Dismiss button as a sibling of `#error-panel`, so the panel's text stays exactly the error. It calls the existing `clearError`.

### 5. Left sidebar
`components/readiness-panel.js`, `components/service-status.js`, `style.css`
- Readiness: one line per family with an icon and plain name (Language model, Speech to text, Voice output, Wake word, Push to talk), with runtime and device as small secondary text.
- Show the reason inline when a family is not ready. Today it is only a tooltip.
- Remove the override that marks CPU TTS ready even when the backend says it is not, so this panel agrees with System State.
- Services: one line each, with detail shown only when unreachable and "optional" kept visible.

### 6. Right sidebar
`index.html`, `components/resident-voice.js`, `components/wake-indicator.js`, `main.js`, `style.css`
- Remove the redundant "Operator" heading. Personality shows its description only; profile load errors stay visible.
- Resident Voice and Wake each show one summary line. Stream, detection, score and provider fields move into a `<details>`; degraded reasons and wake failures stay outside it.
- Put the `<details>` in `index.html` and update only its contents, so polling cannot close it.
- Rebuild voice and mode options only when the list changes; otherwise update `value`.

### 7. Diagnostics
`index.html`, `main.js`
- Group the three disclosures under one collapsed Diagnostics disclosure, keeping their ids, titles and order. Opening from System State opens the group and the relevant section.

### 8. Shared styles
`style.css`
- Sentence-case labels, quieter panel borders and shadows, and consistent hover states. These reach Advanced Controls.
- Keep the 12px floor, focus rings, reduced-motion rule, appearance presets and 820px breakpoint. At narrow widths the conversation comes first and the page scrolls.

## Reuse

`ui/dom.js` (`appendText`, `button`), `ui/format.js` (`humanize`, `formatTime`, `errorMessage`) and the existing tokens. No new modules.

## Tests and docs

Extend existing tests; add no new files.
- `app.test.mjs`: temporary presence, startup log, personality text, Enter/Shift+Enter, Ctrl+Space from the text box and blocked in a dialog, Dismiss, New messages, and polling that leaves option nodes and open details intact.
- `status.test.mjs`: turn word and steps, inline readiness reason, CPU TTS reported not ready.
- `layout.test.mjs` and `shell.test.mjs`: only assertions whose markup intentionally changed. The approval-shortcut test stays as is.
- Update ADR 0008 (sidebar presentation) and ADR 0014 (turn status, presence, composer) in Implementation and Confirmation. Neither decision changes.

## Verification

1. Before editing, run `npm --prefix desktop run dev` and capture the current window at 1180x760 as the baseline.
2. Inner loop: `npm --prefix desktop test`.
3. In the native window on windows-amd64, check:
   - 1180x760, a maximised window and under 820px wide; Larger font and Compact density
   - a typed turn, a multi-line message, and Ctrl+Space with a draft in progress
   - a voice turn, an approval, a forced error and its dismissal
   - an open dropdown and open details lasting through at least two polls (6 s or more)
   - keyboard-only use and every Advanced Controls category for style regressions
4. Closeout: `backend/.venv/Scripts/python scripts/validate_desktop.py regression`.

Anything the host cannot exercise, such as live microphone input, is reported as SKIPPED.
