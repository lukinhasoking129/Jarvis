# Jarvis

![Jarvis Central screen](screenshot.png)

A personal AI assistant for Windows, with an Electron desktop window and a Python backend.

## About
Jarvis is a personal assistant that runs on your Windows PC. It keeps long-term memory about its user in a local SQLite database (`memory.py`). It can use Google Gemini models in the cloud (`core.py`) or Ollama models running on your PC (`model_profiles.py`).

The interface is in Brazilian Portuguese (`central_web.html`), and the default voice is `pt-BR-AntonioNeural` (`audio.py`). The app runs only on Windows (`tools/foundation.py`).

It is a personal project, and it is still in development. Some parts are marked as experimental in `LEIA-ME.md`.

## Features
- Chat with Gemini in the cloud. The default model is `gemini-3.1-flash-lite` (`core.py`), and the live voice mode uses `gemini-live-2.5-flash-native-audio` (`core.py`).
- Local mode: a speech-to-text, LLM and text-to-speech pipeline that runs on your PC with Whisper, Ollama and Piper (`local_providers/engine_pipeline.py`; `local_providers/stt_whisper.py`; `local_providers/tts_piper.py`).
- Long-term memory stored in a local SQLite database (`memory.py`).
- Index of folders you choose, with `.txt`, `.md`, `.py`, `.json`, `.pdf` and `.docx` files (`knowledge.py`), stored in SQLite.
- Reminders and routines created by voice or text (`actions.py`: `criar_lembrete_local` and `criar_rotina_local`).
- Control of Windows apps through the accessibility API (`actions.py`, using `uiautomation` from `requirements.txt`).
- Screen capture for visual context (`assistente.py`; `live_audio.py`).
- Google Calendar and Gmail access, read-only by default. Writes need a separate consent (`personal_connectors.py`).
- Local monthly spending limit of US$ 4.00 for Gemini calls (`core.py`). It is a preventive check and does not replace Google billing alerts.

## Tech Stack
- Python 3.14 x64, Windows only (`tools/foundation.py`; `1_INSTALAR.bat`).
- Electron 31.7.7 for the desktop window, product name "Jarvis Central" (`electron_build/package.json`; `electron_build/package-lock.json`).
- JavaScript for the interface (`central_web.js`) and Three.js for the 3D view. Three.js is kept locally in `vendor/three.module.min.js` and served by `central_web_server.py`. Its MIT license is in `vendor/THREE-LICENSE.txt`.
- SQLite for memory and the knowledge index (`memory.py`; `knowledge.py`).
- Google Gemini API and Vertex AI (`providers.py`).
- Ollama for local LLMs (`model_profiles.py`), faster-whisper for speech-to-text (`requirements-voice.txt`), Piper for local voice (`requirements-voice.txt`) and edge-tts (`audio.py`).
- Pillow for screen capture (`requirements.txt`) and uiautomation for Windows accessibility (`requirements.txt`).
- Python `unittest` for the test suite (`LEIA-ME.md`).
- Chrome DevTools Protocol for interface checks (`tools/cdp_tela.mjs`). It is enabled with `JARVIS_CDP_PORT` (`native_wrapper.py`).
- GitHub Actions on `windows-latest` (`.github/workflows/foundation.yml`).

## Getting Started
Requirements:
- Windows, 64-bit (`tools/foundation.py`; `1_INSTALAR.bat`).
- Python 3.14 x64 with Tcl/Tk, and Node.js LTS (`LEIA-ME.md`).
- For cloud mode, a Gemini API key or a Vertex AI setup. For local mode, Ollama with `qwen2.5:7b`, Whisper `base` and the Piper voice `pt_BR-faber-medium` (`LEIA-ME.md`).

The installer does not download models or configure accounts (`1_INSTALAR.bat`).

1. Clone or download this repository.
2. Run `1_INSTALAR.bat`. It creates the `.venv` environment with pinned dependencies.
3. Run `6_INSTALAR_DESKTOP.bat` once to install the Electron runtime. It needs Node.js (`6_INSTALAR_DESKTOP.bat`).
4. Enter your keys in **Settings > Connections** (in the app, "Configurações › Conexões", `providers.py`).
5. Run `2_INICIAR.bat` (or `Central.bat`, which calls it) to start Jarvis (`2_INICIAR.bat`).
6. To check the environment without opening the app, run `5_DIAGNOSTICO.bat` (`LEIA-ME.md`).

Tests:
- `4_TESTAR.bat` runs the selected regression tests. Add `--ui` to include the interface (`4_TESTAR.bat`).
- To run the whole suite: `.venv\Scripts\python.exe -m unittest discover -s tests -v` (`LEIA-ME.md`).

## Project Status
In development. This is a personal project, and the features are not all validated yet. The autonomous mode is marked as experimental, and `LEIA-ME.md` lists what was and was not tested.

The repository has a GitHub Actions workflow (`.github/workflows/foundation.yml`). On each push and pull request, it installs the environment on Windows, runs the contract tests and checks the source for literal secrets.
