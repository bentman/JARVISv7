# JARVISv7 Project Vision

JARVISv7 is a local-first, voice-first personal assistant for real conversation on hardware you own.

It should feel less like a chat window and more like a capable presence: available, interruptible, honest about its limits, and consistent in behavior. You speak naturally. It listens, answers aloud, recovers when interrupted, remembers what it is allowed to remember, and says plainly when something is unavailable or has failed. Text matters too, but it is another doorway into the same assistant, not a separate product.

This document describes the destination. For setup, configuration, and technical details, see [OperationsGuide.md](OperationsGuide.md).

## What JARVIS is

- **Voice-first and desktop-first**, with text as an equal doorway into the same conversation
- **Local by default**, using external services only when you choose
- **Honest about your machine**, matching capabilities to what this hardware can actually run
- **Predictable and inspectable**, keeping memory, preferences, and permissions outside the model
- **Interruptible**, with a clear live presence when listening, thinking, searching, or speaking
- **Extensible on purpose**, growing through clear, permissioned capabilities rather than hidden side effects

## What JARVIS is not

- A text chatbot with a microphone bolted on
- A cloud service disguised as a local assistant
- A black box that hides what it heard, searched, remembered, or ran
- A system that claims features it cannot back up on your hardware

## Seven promises

Each promise rests on the ones before it. Later capabilities build on earlier ones without weakening them.

1. **Know the machine.** Before promising anything, JARVIS checks what this computer can actually support and never claims an untested path works until it is proven.

2. **One honest interaction loop.** Voice and text share one path. At any moment you can see what state JARVIS is in, what it heard, what it used, what failed, and what happens next.

3. **A mind with boundaries.** The AI model interprets, reasons, and suggests. The application owns state, permissions, actions, and recovery—not the model.

4. **Memory with meaning.** Different kinds of memory stay separate and open to you:
   - **This turn:** Context needed to finish the current reply.
   - **This conversation:** Active context within your chosen conversation.
   - **Past conversations:** Saved history you can resume, delete, or let JARVIS look up when asked.
   - **Your notes:** Preferences and facts you edit directly—not silent guesses.
   - **Records:** What happened and why, kept for inspection rather than treated as memory.

5. **Permissioned action.** Any real-world action or external lookup must be discoverable, authorized, cancellable, and clearly reported afterward. Asking in plain English never grants hidden permission.

6. **Clean ways to grow.** New abilities—settings, reusable prompts, skills, tools, external connections, and background helpers—arrive in predictable shapes that respect the same permissions as everything else.

7. **Helpers built on the assistant, not instead of it.** Opt-in agents share the same conversation, approvals, and limits as a normal turn, and JARVIS stays completely useful with every agent turned off.

## What it should feel like

Immediate, dependable, private, understandable, and interruptible. You should not have to think about the plumbing to use it.

JARVISv7 succeeds when it behaves like a real local assistant rather than a collection of AI demos.
