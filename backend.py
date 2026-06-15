from fastapi import FastAPI, File, UploadFile, Query, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse

import os
import json
import shutil
import requests
import pandas as pd

# LangChain Core
from langchain_chroma import Chroma
from langchain_ollama import OllamaEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

# Accuracy Pipeline
from docling.document_converter import DocumentConverter

# Initialize global components
doc_converter = DocumentConverter()
CHROMA_PATH = "chroma_db"

# ---------------------------------------------------------------------------
# Optional accuracy tools (FlashRank)
# ---------------------------------------------------------------------------
try:
    from langchain.retrievers.contextual_compression import (
        ContextualCompressionRetriever,
    )
    from langchain_community.document_compressors.flashrank import FlashrankRerank

    print("Accuracy tools (FlashRank) loaded successfully.")
except ImportError:
    print("FlashRank not found. Running in Standard Search mode.")
    ContextualCompressionRetriever = None
    FlashrankRerank = None

# ---------------------------------------------------------------------------
# FastAPI App Initialization
# ---------------------------------------------------------------------------
app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

embeddings = OllamaEmbeddings(model="nomic-embed-text")

# CSV category folders
CSV_CATEGORY_FOLDERS = [
    ("institutionsinternal", "data/csv_institutions_internal"),
    ("contactsinternal", "data/csv_contacts_internal"),
    ("institutions", "data/csv_institutions"),
    ("contacts", "data/csv_contacts"),
    ("relations", "data/csv_relations"),
]

# Ensure directories exist
for _, folder in CSV_CATEGORY_FOLDERS:
    os.makedirs(folder, exist_ok=True)

os.makedirs("data/notes_storage", exist_ok=True)
os.makedirs("data/pdf_storage", exist_ok=True)

# ---------------------------------------------------------------------------
# 0. Serve Frontend
# ---------------------------------------------------------------------------
@app.get("/")
def serve_homepage():
    """Serve the main frontend HTML file."""
    return FileResponse("index.html")


app.mount("/static", StaticFiles(directory="."), name="static")

# ---------------------------------------------------------------------------
# 1. Accuracy Calculator (Pandas)
# ---------------------------------------------------------------------------
def get_hard_counts(query: str) -> str:
    """Return a count of matching records based on a natural-language query."""
    query_l = query.lower().replace("?", "")

    # Determine which folder to search
    if any(x in query_l for x in ["contact", "person"]):
        target_folders = ["data/csv_contacts"]
    elif any(x in query_l for x in ["institution", "university"]):
        target_folders = ["data/csv_institutions"]
    else:
        target_folders = ["data/csv_relations"]

    # Extract search keywords
    words = query_l.split()
    ignore_words = [
        "how",
        "many",
        "active",
        "relations",
        "from",
        "the",
        "are",
        "there",
        "in",
    ]
    targets = [w.strip() for w in words if len(w) > 2 and w not in ignore_words]

    if not targets:
        return ""

    total_found = 0

    for folder in target_folders:
        if not os.path.exists(folder):
            continue

        for filename in os.listdir(folder):
            if not filename.endswith(".csv"):
                continue

            file_path = os.path.join(folder, filename)

            # Try multiple encodings
            for enc in ["utf-16", "utf-8-sig", "cp1252", "latin-1"]:
                try:
                    df = pd.read_csv(file_path, encoding=enc, sep=None, engine="python")
                    temp_df = df.copy()

                    # Case-insensitive search for "Status" column
                    status_col = next(
                        (c for c in temp_df.columns if c.lower() == "status"), None
                    )

                    # Filter for "Active" if query requests it
                    if "active" in query_l and status_col:
                        temp_df = temp_df[
                            temp_df[status_col]
                            .astype(str)
                            .str.strip()
                            .str.lower()
                            == "active"
                        ]

                    # Apply keyword filters
                    for t in targets:
                        mask = temp_df.apply(
                            lambda row: row.astype(str)
                            .str.contains(t, case=False)
                            .any(),
                            axis=1,
                        )
                        temp_df = temp_df[mask]

                    total_found += len(temp_df)
                    break  # Stop trying encodings if successful

                except Exception:
                    continue

    if total_found > 0:
        return (
            f"[SYSTEM DATABASE ALERT]: Found {total_found} verified records "
            f"matching your search."
        )

    return ""
# ---------------------------------------------------------------------------
# 2. Structural Sync (Docling)
# ---------------------------------------------------------------------------

def sync_database():
    """Rebuild the AI memory database from PDFs, CSVs, and notes."""
    # 1. Wipe old memory to prevent HNSW segment corruption
    if os.path.exists(CHROMA_PATH):
        try:
            shutil.rmtree(CHROMA_PATH)
            print("--- Memory Cleared for Fresh Sync ---")
        except Exception:
            pass

    documents = []

    # -----------------------------------------------------------------------
    # 2. Agreement PDFs
    # -----------------------------------------------------------------------
    if os.path.exists("data/pdf_storage"):
        for filename in os.listdir("data/pdf_storage"):
            if not filename.endswith(".pdf"):
                continue

            try:
                print(f"Reading Agreement PDF: {filename}...")
                result = doc_converter.convert(
                    os.path.join("data/pdf_storage", filename)
                )
                text = result.document.export_to_markdown()
                documents.append(f"SOURCE PDF: {filename}\n{text}")
            except Exception:
                continue

    # -----------------------------------------------------------------------
    # 3. CSV Records
    # -----------------------------------------------------------------------
    for _, folder in CSV_CATEGORY_FOLDERS:
        if not os.path.isdir(folder):
            continue

        for filename in os.listdir(folder):
            if not filename.endswith(".csv"):
                continue

            print(f"Reading CSV: {filename}...")

            file_path = os.path.join(folder, filename)

            for enc in ["utf-16", "utf-8-sig", "cp1252", "latin-1"]:
                try:
                    df = pd.read_csv(
                        file_path,
                        encoding=enc,
                        sep=None,
                        engine="python",
                    )

                    for i, row in df.iterrows():
                        row_data = " | ".join(
                            f"{col}: {val}"
                            for col, val in row.items()
                            if pd.notna(val)
                        )
                        documents.append(
                            f"CSV {folder} File {filename} Row {i}: {row_data}"
                        )

                    break  # Stop trying encodings if successful

                except Exception:
                    continue

    # -----------------------------------------------------------------------
    # 4. Notes (PDF + TXT)
    # -----------------------------------------------------------------------
    if os.path.exists("data/notes_storage"):
        for filename in os.listdir("data/notes_storage"):
            file_path = os.path.join("data/notes_storage", filename)

            # PDF notes
            if filename.endswith(".pdf"):
                try:
                    print(f"Reading Note PDF: {filename}...")
                    result = doc_converter.convert(file_path)
                    text = result.document.export_to_markdown()
                    documents.append(f"SOURCE NOTE PDF: {filename}\n{text}")
                except Exception as e:
                    print(f"Error reading Note PDF {filename}: {e}")

            # TXT notes
            elif filename.endswith(".txt"):
                try:
                    with open(file_path, "r", encoding="utf-8") as file:
                        documents.append(f"NOTE {filename}: {file.read()}")
                except Exception:
                    continue

    # -----------------------------------------------------------------------
    # 5. Save to Disk
    # -----------------------------------------------------------------------
    if documents:
        print("✓ Saving all data to AI Memory... Please wait.")

        splitter = RecursiveCharacterTextSplitter(
            chunk_size=1200,
            chunk_overlap=150,
        )
        chunks = splitter.create_documents(documents)

        Chroma.from_documents(
            chunks,
            embeddings,
            persist_directory=CHROMA_PATH,
        )

        print("✓ DATABASE SYNC COMPLETE! You can now talk to the AI.")
    else:
        print("⚠ No documents found to sync.")


# ---------------------------------------------------------------------------
# Chat Streaming Endpoint
# ---------------------------------------------------------------------------
@app.get("/chat_stream")
async def chat_stream(message: str = Query(...)):
    """Stream AI responses with context from the vector database."""
    hard_data = get_hard_counts(message)

    # Require sync before answering
    if not os.path.exists(CHROMA_PATH):
        async def err():
            yield "Please sync database first."
        return StreamingResponse(err(), media_type="text/plain")

    db = Chroma(
        persist_directory=CHROMA_PATH,
        embedding_function=embeddings,
    )

    # Retrieve relevant documents
    if FlashrankRerank is not None:
        try:
            base_retriever = db.as_retriever(search_kwargs={"k": 50})
            compressor = FlashrankRerank()
            retriever = ContextualCompressionRetriever(
                base_compressor=compressor,
                base_retriever=base_retriever,
            )
            relevant = retriever.invoke(message)
        except Exception:
            relevant = db.similarity_search(message, k=30)
    else:
        relevant = db.similarity_search(message, k=30)

    context = "\n\n".join(doc.page_content for doc in relevant)

    # -----------------------------------------------------------------------
    # Smart System Prompt
    # -----------------------------------------------------------------------
    system_prompt = f"""
You are a University Partnership Auditor.

STRICT RESPONSE RULES:
1. If the user says 'hi', 'hello', or similar greetings, respond with:
   'Hello! I am your Partnership Auditor. How can I help you with your data today?'
   Do NOT provide reports or data.
2. For data questions: Use the [SYSTEM DATABASE ALERT] below for all counts.
3. For 'report' or 'audit' requests: Provide a detailed breakdown with sections and tables.
4. Otherwise, be direct and professional.
5. DATA INTEGRITY: If [SYSTEM DATABASE ALERT] is blank or 0, do NOT guess numbers.
   State that no verified CSV records were found.

[SYSTEM DATABASE ALERT]:
{hard_data}
"""

    # -----------------------------------------------------------------------
    # Streaming Generator
    # -----------------------------------------------------------------------
    def event_generator():
        url = "http://localhost:11434/api/chat"

        # Only include full context for real questions
        user_content = f"USER QUESTION: {message}"
        if len(message) > 5:
            user_content = (
                f"CONTEXT FROM DOCUMENTS:\n{context}\n\n{user_content}"
            )

        payload = {
            "model": "llama3.1:70b",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "stream": True,
            "options": {"num_ctx": 64000, "temperature": 0},
        }

        with requests.post(url, json=payload, stream=True, timeout=600) as r:
            for line in r.iter_lines():
                if not line:
                    continue

                try:
                    data = json.loads(line.decode("utf-8"))
                    chunk = data.get("message", {}).get("content", "")
                    if chunk:
                        yield chunk
                except Exception:
                    continue

    return StreamingResponse(event_generator(), media_type="text/plain")
# ---------------------------------------------------------------------------
# 4. Instant Uploads + Sync Button
# ---------------------------------------------------------------------------

@app.post("/upload_csv")
async def upload_csv(file: UploadFile = File(...)):
    """Upload a CSV file and store it in the correct category folder."""
    # Determine target folder based on filename
    target = next(
        (folder for key, folder in CSV_CATEGORY_FOLDERS
         if key in file.filename.lower()),
        "data/csv_institutions",
    )

    # Wipe old CSVs in the target folder
    if os.path.exists(target):
        for filename in os.listdir(target):
            try:
                os.remove(os.path.join(target, filename))
            except Exception:
                pass

    # Save uploaded file
    file_path = os.path.join(target, file.filename)
    with open(file_path, "wb") as f:
        f.write(await file.read())

    return {"status": f"Uploaded {file.filename}. Click SYNC."}


@app.post("/upload_pdf")
async def upload_pdf(file: UploadFile = File(...)):
    """Upload a PDF agreement file."""
    folder = "data/pdf_storage"
    os.makedirs(folder, exist_ok=True)

    file_path = os.path.join(folder, file.filename)
    with open(file_path, "wb") as f:
        f.write(await file.read())

    return {"status": f"Uploaded {file.filename}. Click SYNC."}


@app.post("/upload_notes")
async def upload_notes(file: UploadFile = File(...)):
    """Upload notes (PDF or TXT). Old notes are wiped first."""
    folder = "data/notes_storage"
    os.makedirs(folder, exist_ok=True)

    # Wipe old notes
    for filename in os.listdir(folder):
        try:
            os.remove(os.path.join(folder, filename))
        except Exception:
            pass

    # Save uploaded file
    file_path = os.path.join(folder, file.filename)
    with open(file_path, "wb") as f:
        f.write(await file.read())

    return {"status": f"Uploaded {file.filename}. Click SYNC."}


# ---------------------------------------------------------------------------
# Sync Status + Sync Trigger
# ---------------------------------------------------------------------------
import time


@app.get("/sync_status")
async def get_sync_status():
    """Return the last time the AI memory database was synced."""
    if os.path.exists(CHROMA_PATH):
        ctime = os.path.getmtime(CHROMA_PATH)
        last_sync = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ctime))
        return {"status": f"Last Sync: {last_sync}"}

    return {"status": "Last Sync: Not yet synced"}


@app.post("/sync_now")
async def sync_now():
    """Trigger a full database sync."""
    sync_database()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    return {"status": f"AI Memory Updated Successfully! ({now})"}


# ---------------------------------------------------------------------------
# Institutions API (Map Data)
# ---------------------------------------------------------------------------
@app.get("/institutions")
def get_institutions():
    """Return cleaned institution coordinates for the map."""
    import re

    folder = "data/csv_institutions"

    if not os.path.exists(folder):
        return {"error": "data/csv_institutions folder not found", "data": []}

    csv_files = [f for f in os.listdir(folder) if f.endswith(".csv")]
    if not csv_files:
        return {"error": "No CSV files found", "data": []}

    file_path = os.path.join(folder, csv_files[0])

    # Try reading CSV
    try:
        df = pd.read_csv(file_path, encoding="utf-16", sep="\t")
    except Exception as e:
        return {"error": f"Failed to read CSV: {str(e)}", "data": []}

    # Column candidates
    name_candidates = [
        "Name", "Name translated", "Institution Name", "Partner Name"
    ]
    lat_candidates = [
        "Latitude", "Lat", "GPS Latitude", "Latitude (WGS84)", "Geo Latitude"
    ]
    lng_candidates = [
        "Longitude", "Lng", "GPS Longitude", "Longitude (WGS84)", "Geo Longitude"
    ]
    country_candidates = ["Country", "Parent Institution: Country"]

    # Resolve columns
    name_col = next((c for c in name_candidates if c in df.columns), None)
    lat_col = next((c for c in lat_candidates if c in df.columns), None)
    lng_col = next((c for c in lng_candidates if c in df.columns), None)
    country_col = next((c for c in country_candidates if c in df.columns), None)

    def clean_coord(value):
        """Normalize and convert coordinate values to float."""
        if pd.isna(value):
            return None

        value = str(value)

        # Normalize unicode dashes and spaces
        value = (
            value.replace("\u2212", "-")
            .replace("\u2013", "-")
            .replace("\u2014", "-")
            .replace("\u00A0", " ")
        )

        # Remove leading slashes
        value = value.lstrip("/")

        # Convert comma decimals
        if "," in value and "." not in value:
            value = value.replace(",", ".")

        # Keep only valid characters
        value = re.sub(r"[^\d\.\-\+]", "", value)

        try:
            return float(value)
        except Exception:
            return None

    cleaned_rows = []

    for _, row in df.iterrows():
        name = row.get(name_col)

        # Country fallback
        country = row.get(country_col) if country_col else ""
        if (
            not country
            or str(country).strip() == ""
            or str(country).lower() == "nan"
        ) and "Country.1" in df.columns:
            country = row.get("Country.1", "")

        lat = clean_coord(row.get(lat_col))
        lng = clean_coord(row.get(lng_col))

        # Skip invalid coordinates
        if lat is None or lng is None:
            continue
        if lat == 0 and lng == 0:
            continue

        # Auto-detect swapped coordinates
        if abs(lat) > 90 and abs(lng) <= 180:
            lat, lng = lng, lat
        elif abs(lng) > 180 and abs(lat) <= 90:
            lat, lng = lng, lat

        # Skip out-of-range values
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            continue

        cleaned_rows.append(
            {
                "Name": name,
                "Latitude": lat,
                "Longitude": lng,
            }
        )

    return cleaned_rows
