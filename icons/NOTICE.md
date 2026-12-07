# Client icons

The small icons next to each tool's name in the dashboard (tab row, Settings) are served
from this folder at `/icons/<id>.svg`. The macOS menu bar app bundles the same files (macos/build.sh
copies them into the app). Nothing is loaded from the internet.

## Source and licence

Every icon except `unknown.svg` is the monochrome SVG from **Lobe Icons**
(https://github.com/lobehub/lobe-icons, npm package `@lobehub/icons-static-svg` 1.107.0,
repository at commit 5034719, 30 Nov 2026). The Lobe Icons project is MIT licensed: the licence
text is in `LOBE-ICONS-LICENSE.txt`. The only edits are removing the inline `style`, `width`,
`height` and `<title>` so the dashboard can size and colour the icon itself.

`unknown.svg` (the neutral fallback for a tool with no icon here) was drawn for this project and is
covered by the repository licence.

| File | Shows for | Brand owner (where not clear from the tool's name, the project) |
| --- | --- | --- |
| `claude.svg` | Claude Code | Anthropic |
| `codex.svg` | Codex | OpenAI |
| `grok.svg` | Grok (CLI and Grok Bot) | xAI |
| `antigravity.svg` | Antigravity | Google |
| `gemini.svg` | Gemini CLI | Google |
| `opencode.svg` | OpenCode | The OpenCode project |
| `cursor.svg` | Cursor | Anysphere |
| `copilot.svg` | GitHub Copilot CLI | GitHub (Microsoft) |
| `amp.svg` | Amp | Sourcegraph |
| `cline.svg` | Cline | The Cline project |
| `goose.svg` | Goose | The Goose project |
| `kimi.svg` | Kimi | Moonshot AI |
| `qwen.svg` | Qwen | Alibaba |
| `dsh.svg` | DeepSeek Harness (DeepSeek's mark) | DeepSeek |
| `openclaw.svg` | OpenClaw | The OpenClaw project |
| `pi.svg` | pi-agent | The pi project |
| `kilo.svg` | Kilo | The Kilo Code project |

Tools with no icon here (for example Droid, Codebuff, ZCode, Hermes Agent (its logo file is 20 KB, too heavy to ship)) show `unknown.svg`.

## Trademarks

The MIT licence covers the Lobe Icons collection, not the marks themselves. Each logo is a
trademark of its owner and is shown only to identify that owner's tool next to usage numbers from
that tool's own local files. It does not suggest endorsement. Check each owner's brand guidelines
before using these icons anywhere other than this dashboard, and remove or replace one on request
(replace the file here; nothing else changes). The Simple Icons set (CC0, https://simpleicons.org)
was checked first but has no OpenAI, xAI, Grok or Antigravity icon, so one source is used for all.
