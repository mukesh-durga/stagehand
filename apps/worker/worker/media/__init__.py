"""Local media processors (Phases 41–44): PDF text and rendering (PDFium),
OCR (Tesseract), speech-to-text (whisper.cpp), embeddings (Ollama).

All external programs run through ``proc.run_cancellable``: no shell, a fixed
argument list, a time limit, and a kill when the run is cancelled or its
deadline passes.
"""
