# UC-Intelligence-Hub Developer Guide

The UC-Intelligence-Hub is a local, Retrieval-Augmented Generation (RAG) web application built to analyze and query university partnership data. It utilizes FastAPI for the backend, LangChain and ChromaDB for document retrieval, and a local Ollama instance for embeddings and LLM inference.

## Prerequisites

Before running this project, ensure you have the following installed on your system:

- Python 3.9+
- Ollama (for running local AI models)
  
## 1. Local AI Model Setup (Ollama)

1. Install Ollama.
2. Pull the required embedding model (used for vectorizing text):

```bash
ollama pull nomic-embed-text 
```

1. Pull the required LLM for chat inference:

```bash
ollama pull llama3.1:70b
```

> Note: The llama3.1:70b model is very large and requires significant RAM/VRAM. If you are developing on a machine with limited resources, you may want to temporarily change the model in backend.py (inside the chat_stream function) to llama3.1:8b and pull that instead.

## 2. Python Environment Setup

It is highly recommended to use a virtual environment to manage dependencies.

1. **Create the Conda environment from the provided configuration:**

```bash
conda env create -f environment.yml
```

2. **(Optional) Install Accuracy Enhancers: The application optionally uses FlashRank to rerank and compress document retrieval for better accuracy.**

The application optionally uses `FlashRank` to rerank and compress document retrieval for better accuracy.

```bash
pip install langchain-community
```

## 3. Running the Application

Once your dependencies are installed and your Ollama server is running (usually runs automatically as a background service after installation), you can start the backend.

1. **Start the FastAPI server:**

```bash
uvicorn backend:app --reload
```

> The --reload flag enables auto-reloading so the server will restart whenever you save changes to backend.py.

1. **Access the application:** Open your web browser and navigate to: <http://localhost:8000>

## 4. Application Architecture

- `**backend.py**`: The main FastAPI application.
  - Initializes local storage directories for CSVs, PDFs, and Notes on startup.
  - Provides file upload endpoints (`/upload_csv`, `/upload_pdf`, `/upload_notes`).
  - Contains the `/sync_now` endpoint which uses `docling` to parse documents, chunk them via `RecursiveCharacterTextSplitter`, and save embeddings to a local `chroma_db` folder.
  - Contains the `/chat_stream` endpoint which queries the Chroma database and streams a response from the local Ollama LLM.
  - Serves the frontend static files.

- `**script.js**`: Handles the client-side interactions, form submissions, SSE streaming for the chat response, and Leaflet map rendering.
- **Data Storage:**
  - `chroma_db/`: Directory containing the local vector database.
  - `data/`: Centralized data directory excluded from version control containing all raw uploads.
    - `csv_*/`, `pdf_storage/`, `notes_storage/`: Directories created dynamically within `data/` to hold uploaded raw files.

## 5. Development & Testing

When developing, keep in mind:

- **Memory Wipes:** Clicking "Sync" (`/sync_now`) completely wipes the `chroma_db` folder and rebuilds the vector store from scratch to prevent HNSW segment corruption. For large datasets, this might take several minutes.
- **Hard Counts Database Alert:** The `/chat_stream` endpoint uses a clever Pandas-based exact match filter (`get_hard_counts`) to pre-inject hard counts into the LLM system prompt. If you modify the naming conventions of your CSV columns, you will need to update the column target names in `get_hard_counts`.
