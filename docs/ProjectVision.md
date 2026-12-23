# JARVISv7 Project Vision

JARVISv7 is a local-first, voice-first personal assistant for real conversation on hardware you own.

It should feel less like a chat window and more like a capable presence: available, interruptible, honest about its limits, and consistent in personality. You speak naturally. It listens, answers aloud, recovers when interrupted, remembers what it is allowed to remember, and says plainly when something is unavailable or has failed.

Text matters too, but it is another doorway into the same assistant, not a separate product.

This document says where the project is going. [architecture.md](architecture.md) holds the rules that keep it on course.

## What JARVIS is

- voice-first and desktop-first, with useful command-line surfaces
- local by default, with cloud use only by choice
- aware of its hardware from the moment it starts
- predictable in how it runs, and explicit about memory, policy, and action
- interruptible, with a personality
- extensible through a few familiar shapes
- able to delegate to agents only because the assistant underneath is dependable

## What JARVIS is not

- a text chatbot with speech attached
- a cloud service disguised as a local assistant
- a pile of unrelated integrations
- a prompt-driven command shell with hidden state
- a system that advertises what it cannot prove

## Seven promises

Each promise rests on the ones before it. Later work may influence an earlier layer but must never weaken it.

1. **Know the machine.** Before promising anything, JARVIS learns what this computer can support, and every part of the system shares that answer. Other kinds of host may be configured before anyone can test them, but they are never claimed as working until someone has.

2. **One honest interaction loop.** Voice and text share one path. At any moment JARVIS can say what state it is in, what it heard, what context it used, what it tried, what failed, what it kept, and what happens next. This loop is the heart of the project; everything else strengthens it rather than routing around it.

3. **A mind with boundaries.** Models interpret, synthesize, and propose. The application owns state, permissions, action, and recovery. Personality, memory, and policy live outside the model, where they can be inspected and changed.

4. **Memory with meaning.** Different memories serve different purposes and are kept apart:

   | Memory | Purpose |
   |---|---|
   | Present turn | Finish this request, then disappear |
   | Active conversation | Keep related turns coherent, within bounds |
   | Events | Recall what happened and when |
   | Facts | Keep what stays true, with its source, open to correction |
   | Procedures | Reuse a way of working, carried as skills |
   | Profile | Hold preferences you edit directly, not guesses |
   | Evidence | Reconstruct what happened; not memory unless retrieved on purpose |

   Being able to retrieve something is not permission to keep it.

5. **A governed ability to act.** A capability is real only when it can be found, authorized, run, observed, cancelled, failed safely, and explained afterward. JARVIS never gains authority because a prompt asked for it.

6. **Reusable ways to grow.** New abilities arrive through recognizable shapes, not special cases:

   | Shape | What it is |
   |---|---|
   | Settings | Your choices and defaults; detected facts and secrets stay separate |
   | Instructions | Lasting guidance on behavior; not a substitute for policy |
   | Prompts | Templates you start on purpose |
   | Skills | Portable know-how, with optional scripts and examples |
   | Tools | Actions with clear inputs, results, and side effects |
   | MCP connections | A boundary to outside capability; not an agent, and not trusted by default |
   | Hooks | Fixed actions tied to visible events |
   | Plugins | Packages that bundle other shapes |
   | Providers and connectors | Named sources of models, services, or accounts |

7. **Agents built on the assistant, not instead of it.** An agent has a role, a purpose, limited capabilities and memory, and a clear finish. It uses the same foundations as any ordinary turn. JARVIS stays fully useful with every agent switched off.

## What it should feel like

Immediate, dependable, private, understandable, interruptible, and personal. You should not have to think about architecture.

The defining quality is not the number of features. It is coherence.

## What counts as done

Work is complete only when it does its job in the real product, on the hardware it claims to support. Tests, logs, and reports support that conclusion; they do not replace it.

JARVISv7 succeeds when it behaves like a real local assistant rather than a text system surrounded by AI features. It may become broad, but it should never become vague.
