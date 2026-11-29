# DUCK AI Chatter

OnlyFans AI chatter for macOS (DUCK TRAFF). The app checks fans through the OnlyMonster API every 30 s - 5 min;
replies are written by the built-in brain (Claude API, or any OpenAI-compatible model) or by a Claude session through
the MCP server `duck-chatter`.

Sales chatter (v2): sexts with adult fans in the model's voice and sells PPV from her menu by itself, no approval queue.
OnlyFans hard limits live in `guardrails.py` (minors/age-play, incest, animals, non-consent, violence, drugs, meeting,
off-platform payments, invented content, no selling to broke fans, honest about AI). The prompt is in `playbook.py`.
Features: fans CRM, follow-ups (remind unopened PPV), PPV from the OnlyMonster Vault, extras (customs/live -> order to a human),
purchase tracking, broadcasts, daily Telegram report.

## Tests
`python3 -m pytest tests/` - 220+ offline tests (guardrails, sales rules, pushy-fan conversations with a scripted brain,
error handling, 500-fan stress, HTTP load). `sim_test.py` runs the same kind of chats against the real brain (needs a key).

## Install on a new Mac
1. Install Claude Code and log in with your Claude subscription.
2. `git clone https://github.com/producklest-dot/duck-ai-chatter.git ~/Apps/duck-ai-chatter`
   (or Code -> Download ZIP on GitHub, unzip into ~/Apps/duck-ai-chatter)
3. Open `~/Apps/duck-ai-chatter/DUCK AI Chatter.app` (first start installs components, 1-2 min;
   if macOS blocks it: right-click -> Open). Optionally drag it to the Dock.
4. In the app: Settings -> OnlyMonster key (+ Telegram), Models -> Load my models, paste each model's voice.
5. Home -> "Connect Claude", restart Claude once, then "Copy command" and paste it into Claude.

## Update
Double-click `update.command` (or `git pull`), then restart the app.

Keys stay in local `config.json` (not in git). App log: `~/Library/Logs/duck-ai-chatter.log`.
