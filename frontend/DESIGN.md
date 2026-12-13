# ProcureGraph UI direction

Sources: `ui-ux-pro-max` design-system search ("B2B procurement operations dashboard", density 8, motion 5) and the frontend-design brief process. Brand colors from the product spec override the search's suggested blues.

## Tokens
| Role | Hex | Meaning |
|---|---|---|
| canvas | `#0A1120` | page background (with a faint indigo dot grid: graph paper for a graph product) |
| surface | `#0F172A` | sidebar, panels (spec Deep Slate) |
| raised | `#16213A` | hover / selected rows |
| line | `#23314F` | 1px borders |
| indigo | `#6366F1` | the agent is working; primary actions |
| emerald | `#10B981` | money: received quotes, best landed cost, sandbox safety |
| amber | `#F59E0B` | reserved for moments that need a human (checkpoints, exceptions) |
| rose | `#F43F5E` | failures only |

Type: Fira Sans for UI; Fira Code (tabular) only for figures that get compared: prices, lead times, RFQ IDs. Sentence case everywhere; no all-caps labels.

## Layout
App shell: requests list (left) | stage-driven workspace (centre) | live activity rail (right, drawer below 1280px). The workspace shows only what the current pipeline stage needs.

## The one bold element
The pipeline is drawn as the logo's node graph (`PipelineStepper`), and the new-request screen has a slow 3D version of the same graph (`GraphHero3D`, react-three-fiber, lazy-loaded, ~270 kB gzip only on that screen). Everything else stays flat: dense tables never tilt or bounce. The intake card has a gentle mouse-tracked tilt.

## Motion rules
- Motion answers state: new quote rows flash emerald once, alerts slide in, drawers spring.
- `prefers-reduced-motion` stops the 3D animation, tilt and CSS animations.
- Don't use CSS `mask-image` over the WebGL canvas (it blanked the canvas in Chromium); use a gradient overlay.

## Component sources
21st.dev Magic MCP was not connected in the build session, so components are hand-built in shadcn style with Tailwind tokens. Swapping in 21st.dev components later: keep the tokens above.
