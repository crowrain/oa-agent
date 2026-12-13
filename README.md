# Local model agent for Open Annihilation

Experimental local LLM strategy controller for Open Annihilation 0.9.7 and the original Total Annihilation game data. The agent uses the game's MCP interface and an OpenAI-compatible chat-completions server. It is an early prototype, not a fully validated autonomous player.

## Setup

1. Obtain the original game data separately. Steam game assets and built binaries are not included.
2. Check out [Open Annihilation 0.9.7](https://github.com/open-annihilation/open-annihilation/tree/v0.9.7), then run `git apply /path/to/open-annihilation-0.9.7.patch` in that checkout. Build it according to its instructions. The patch exposes costs and adds validation of map bounds and build options.
3. Install Python 3 and curl. Set `OA_AGENT_MODEL_URL` to your server's full `/v1/chat/completions` URL if it differs from the default, and set `MODEL` in `agent.py` to the served model name.
4. Run (adjust paths for your system):

```powershell
python agent.py --game C:\path\to\open-annihilation.exe --game-dir "C:\path\to\Total Annihilation" --work-dir .\run-data --stage full --auto-start
```

The default model endpoint is `http://192.168.1.141:8080/v1/chat/completions`, with model `Ciru-MASTERCLASS-Qwen4-35B-A3B-DFlash2-1M`. Run only on a trusted network: observations are sent to that server. Press Enter in the console to stop issuing commands while leaving the game open; close the game to exit. Observations, decisions, errors and orders are recorded in `run-data/decisions.jsonl`. The agent supports single-player, base game only.

For observation only, use `--stage observe`; for construction without army controls, use `--stage economy`. To run Python tests: `python -m unittest test_agent`.

## Current limitations

The model selects broad goals periodically; ordinary code chooses and validates available actions. Building placement is approximate, the supported land building selection is limited, and resource affordability is estimated by the agent rather than strictly enforced by the engine. Invalid, stale and unsupported model responses are rejected and the last accepted goal is retained. The model may keep choosing economy and never progress to combat. Construction and production were exercised in short matches; a fully autonomous battle or victory has not been demonstrated. The upstream full test suite has not been run.

The Open Annihilation patch modifies GPL-3.0-or-later code; see the upstream project for its license and attribution. Do not redistribute proprietary game data.
