# Design

Swiss red editorial: signal red, black, white and greys. `static/design.css` holds the original stylesheet unchanged, and `static/app.css` adds only what
the working pages need, from the same tokens.

| Token | Value | For |
|---|---|---|
| `--red` | `#E30613` | fills and large type |
| `--red-deep` | `#A6000E` | small text on white |
| `--red-bright` | `#FF4438` | text on black |
| `--black`, `--white` | `#0A0A0A`, `#FFFFFF` | |
| `--grey-bg`, `--grey-panel`, `--grey-mid` | `#ECECEA`, `#F2F2F0`, `#595959` | |

- Archivo 400 and 700, IBM Plex Mono 400 and 600. Text lines have at most 65 characters.
- 8 px spacing scale, square corners, hard offset shadows, 96 to 128 px between sections, grain at 4%.
- One filled button per screen: the next step. Everything else is an outline or an underlined link.
- No purple, neon, glow, gradient or emoji.
- Causes never differ by colour alone. Each square also carries a letter: D data, B both, S suspected, ? open, A agent.
- Waiting stages are grey. The first design faded them, which missed the AA contrast.
- Motion stops with *reduced motion*. Pages work from 375 px and with the keyboard.
- The rows to review, the comparison of versions and the test agents use the same parts as the approved design: rules, tabs, outlined buttons, mono data.
- The recorded run on the landing page is written by `scripts/live_path.py --record`. No number on it is typed by hand.
