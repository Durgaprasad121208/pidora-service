# pidora-service

PIDORA Studio backend: P&ID (PDF) + MIL → WinCC / Movicon HMI screens, with an AI designer.

- `pidora/` – P&ID engine: extraction (vector + OCR), screen builder, pipe tidy-up, WinCC and Movicon (.movscr) exporters
- `studio/` – FastAPI app (port 8100), MongoDB, MIL check, AI designer (OpenAI Responses API), AI icons and screenshot → screen

## Run
```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env      # then put your OPENAI_API_KEY in .env
.venv\Scripts\python -m uvicorn studio.api:app --host 127.0.0.1 --port 8100
```
Needs a local MongoDB and Tesseract OCR. The icon library goes in `storage/library` (not in git).
