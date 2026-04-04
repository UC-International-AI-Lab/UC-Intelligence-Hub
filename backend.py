from fastapi import FastAPI, File, UploadFile, Query,Form 
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse
import requests, os, json, pandas as pd, shutil

# Core LangChain Pieces
from langchain_chroma import Chroma
from langchain_ollama import OllamaEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

# NEW ACCURACY PIPES
from docling.document_converter import DocumentConverter

# INITIALIZE ONCE AT STARTUP (Global)
doc_converter = DocumentConverter() 
CHROMA_PATH = "chroma_db"

# --- CLEANED IMPORT BLOCK ---
try:
    from langchain.retrievers.contextual_compression import ContextualCompressionRetriever
    from langchain_community.document_compressors.flashrank import FlashrankRerank
    print(" Accuracy tools (FlashRank) loaded successfully.")
except ImportError:
    print(" Flashrank not found. Running in Standard Search mode.")
    ContextualCompressionRetriever = None
    FlashrankRerank = None

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

embeddings = OllamaEmbeddings(model="nomic-embed-text")

CSV_CATEGORY_FOLDERS = [
    ("institutionsinternal", "csv_institutions_internal"),
    ("contactsinternal", "csv_contacts_internal"),
    ("institutions", "csv_institutions"),
    ("contacts", "csv_contacts"),
    ("relations", "csv_relations"),
]

for _, folder in CSV_CATEGORY_FOLDERS: os.makedirs(folder, exist_ok=True)
os.makedirs("notes_storage", exist_ok=True)
os.makedirs("pdf_storage", exist_ok=True)

# -------------------------------------------------
# 0. SERVE FRONTEND (This fixes the 404!)
# -------------------------------------------------
@app.get("/")
def serve_homepage():
    return FileResponse("index.html")

app.mount("/static", StaticFiles(directory="."), name="static")

# -------------------------------------------------
# 1. ACCURACY CALCULATOR (PANDAS)
# -------------------------------------------------

def get_hard_counts(query: str):
    query_l = query.lower().replace("?", "")
    
    # 1. Folder Selection (Stays the same)
    if any(x in query_l for x in ["contact", "person"]): target_folders = ["csv_contacts"]
    elif any(x in query_l for x in ["institution", "university"]): target_folders = ["csv_institutions"]
    else: target_folders = ["csv_relations"]

    # 2. Extract Search Targets (like 'India')
    words = query_l.split()
    trash = ["how", "many", "active", "relations", "from", "the", "are", "there", "in"]
    targets = [w.strip() for w in words if len(w) > 2 and w not in trash]
    
    if not targets: return ""

    total_found = 0
    for folder in target_folders:
        if not os.path.exists(folder): continue
        for f in os.listdir(folder):
            if f.endswith(".csv"):
                for enc in ['utf-16', 'utf-8-sig', 'cp1252', 'latin-1']:
                    try:
                        df = pd.read_csv(os.path.join(folder, f), encoding=enc, sep=None, engine='python')
                        
                        # --- THE PRECISION FILTER ---
                        # We force it to look at the 'Status' column for 'Active'
                        # and then search for 'India' across the rest of the row
                        temp_df = df.copy()
                        
                        # Case-insensitive column search for 'Status'
                        status_col = next((c for c in temp_df.columns if c.lower() == 'status'), None)
                        
                        if "active" in query_l and status_col:
                            # Only keep rows where the 'Status' column is exactly 'Active'
                            temp_df = temp_df[temp_df[status_col].astype(str).str.strip().str.lower() == "active"]
                        
                        # Apply the rest of the targets (like 'India')
                        for t in targets:
                            mask = temp_df.apply(lambda row: row.astype(str).str.contains(t, case=False).any(), axis=1)
                            temp_df = temp_df[mask]
                            
                        total_found += len(temp_df)
                        break 
                    except: continue
    
    if total_found > 0:
        return f"[SYSTEM DATABASE ALERT]: Found {total_found} verified Records matching your search."
    return ""


# -------------------------------------------------
# 2. STRUCTURAL SYNC (DOCLING)
# -------------------------------------------------

def sync_database():
    # 1. WIPE OLD MEMORY (Prevents the 'HNSW Segment' Crash)
    if os.path.exists(CHROMA_PATH): 
        try: 
            shutil.rmtree(CHROMA_PATH)
            print("--- Memory Cleared for Fresh Sync ---")
        except: pass
        
    documents = []

    # 2. AGREEMENT PDFs
    if os.path.exists("pdf_storage"):
        for f in os.listdir("pdf_storage"):
            if f.endswith(".pdf"):
                try:
                    print(f" Reading Agreement PDF: {f}...")
                    result = doc_converter.convert(os.path.join("pdf_storage", f))
                    text = result.document.export_to_markdown()
                    documents.append(f"SOURCE PDF: {f}\n{text}")
                except: continue

    # 3. CSV RECORDS
    for _, folder in CSV_CATEGORY_FOLDERS:
        if not os.path.isdir(folder): continue
        for f in os.listdir(folder):
            if f.endswith(".csv"):
                print(f" Reading CSV: {f}...")
                for enc in ['utf-16', 'utf-8-sig', 'cp1252', 'latin-1']:
                    try:
                        df = pd.read_csv(os.path.join(folder, f), encoding=enc, sep=None, engine='python')
                        for i, row in df.iterrows():
                            row_data = " | ".join([f"{c}: {v}" for c, v in row.items() if pd.notna(v)])
                            documents.append(f"CSV {folder} File {f} Row {i}: {row_data}")
                        break
                    except: continue

    # 4. NOTES PDFs (The Vanessa Fix)
    if os.path.exists("notes_storage"):
        for f in os.listdir("notes_storage"):
            if f.endswith(".pdf"):
                try:
                    print(f" Reading Note PDF: {f}...")
                    # Using Docling here so it can actually 'read' the Vanessa PDF
                    result = doc_converter.convert(os.path.join("notes_storage", f))
                    text = result.document.export_to_markdown()
                    documents.append(f"SOURCE NOTE PDF: {f}\n{text}")
                except Exception as e:
                    print(f"Error reading Note PDF {f}: {e}")
            elif f.endswith(".txt"):
                try:
                    with open(os.path.join("notes_storage", f), "r", encoding="utf-8") as file:
                        documents.append(f"NOTE {f}: {file.read()}")
                except: continue

    # 5. SAVE TO DISK
    if documents:
        print("?? Saving all data to AI Memory... Please wait.")
        splitter = RecursiveCharacterTextSplitter(chunk_size=1200, chunk_overlap=150)
        chunks = splitter.create_documents(documents)
        Chroma.from_documents(chunks, embeddings, persist_directory=CHROMA_PATH)
        print("? DATABASE SYNC COMPLETE! You can now talk to the AI.")
    else:
        print("?? No documents found to sync.")




@app.get("/chat_stream")
async def chat_stream(message: str = Query(...)):
    hard_data = get_hard_counts(message)
    
    if not os.path.exists(CHROMA_PATH):
        async def err(): yield "Please sync database first."
        return StreamingResponse(err(), media_type="text/plain")
        
    db = Chroma(persist_directory=CHROMA_PATH, embedding_function=embeddings)
    relevant = []
    
    if FlashrankRerank is not None:
        try:
            base_retriever = db.as_retriever(search_kwargs={"k": 50})
            compressor = FlashrankRerank()
            cr = ContextualCompressionRetriever(base_compressor=compressor, base_retriever=base_retriever)
            relevant = cr.invoke(message)
        except: 
            relevant = db.similarity_search(message, k=30)
    else: 
        relevant = db.similarity_search(message, k=30)
    
    context = "\n\n".join([c.page_content for c in relevant])

    # --- NEW SMART SYSTEM PROMPT ---
    # This prevents the AI from giving a full report for "hi"
    system_prompt = f"""You are a University Partnership Auditor. 

    STRICT RESPONSE RULES:
    1. If the user says 'hi', 'hello', or similar greetings, just say 'Hello! I am your Partnership Auditor. How can I help you with your data today?' Do NOT provide any data or reports.
    2. For data questions: Use the [SYSTEM DATABASE ALERT] below for all counts. It is the absolute truth.
    3. If the user asks for a 'report' or 'audit', provide a detailed breakdown with sections and tables.
    4. Otherwise, be direct and professional.
    5. DATA INTEGRITY: If [SYSTEM DATABASE ALERT] is blank or shows 0, do NOT guess a number from the PDF context. State that no verified CSV records were found for that specific search.

    [SYSTEM DATABASE ALERT]:
    {hard_data}"""

    def event_generator():
        url = "http://localhost:11434/api/chat"
        # We limit the context for small talk to keep it clean
        user_content = f"USER QUESTION: {message}"
        if len(message) > 5: # Only send full context if it's a real question
            user_content = f"CONTEXT FROM DOCUMENTS:\n{context}\n\n{user_content}"

        payload = {
            "model": "llama3.1:70b", 
            "messages": [
                {"role": "system", "content": system_prompt}, 
                {"role": "user", "content": user_content}
            ], 
            "stream": True, 
            "options": {"num_ctx": 64000, "temperature": 0}
        }
        
        with requests.post(url, json=payload, stream=True, timeout=600) as r:
            for line in r.iter_lines():
                if line:
                    try:
                        data = json.loads(line.decode("utf-8"))
                        chunk = data.get("message", {}).get("content", "")
                        if chunk: yield chunk
                    except: continue

    return StreamingResponse(event_generator(), media_type="text/plain")
# -------------------------------------------------
# 4. INSTANT UPLOADS + SYNC BUTTON
# -------------------------------------------------

@app.post("/upload_csv")
async def upload_csv(file: UploadFile = File(...)):
    # 1. Target Folder Logic
    target = next((f for k, f in CSV_CATEGORY_FOLDERS if k in file.filename.lower()), "csv_institutions")
    
    # 2. WIPE folder first
    if os.path.exists(target):
        for f in os.listdir(target):
            try: os.remove(os.path.join(target, f))
            except: pass
            
    # 3. SAVE file
    file_path = os.path.join(target, file.filename)
    with open(file_path, "wb") as f:
        f.write(await file.read())
        
    return {"status": f"Uploaded {file.filename}. Click SYNC."}

@app.post("/upload_pdf")
async def upload_pdf(file: UploadFile = File(...)):
    folder = "pdf_storage"
    os.makedirs(folder, exist_ok=True)
    
    # 1. No need to WIPE old PDFs
    
        
    # 2. SAVE file
    file_path = os.path.join(folder, file.filename)
    with open(file_path, "wb") as f:
        f.write(await file.read())
        
    return {"status": f"Uploaded {file.filename}. Click SYNC."}

@app.post("/upload_notes")
async def upload_notes(file: UploadFile = File(...)):
    folder = "notes_storage"
    os.makedirs(folder, exist_ok=True)
    
    # 1. WIPE old Notes
    for f in os.listdir(folder):
        try: os.remove(os.path.join(folder, f))
        except: pass
        
    # 2. SAVE file
    file_path = os.path.join(folder, file.filename)
    with open(file_path, "wb") as f:
        f.write(await file.read())
        
    return {"status": f"Uploaded {file.filename}. Click SYNC."}
##########
### SYNC
##########
import time

@app.get("/sync_status")
async def get_sync_status():
    if os.path.exists(CHROMA_PATH):
        # Get the time the database folder was last modified
        ctime = os.path.getmtime(CHROMA_PATH)
        last_sync = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ctime))
        return {"status": f"Last Sync: {last_sync}"}
    return {"status": "Last Sync: Not yet synced"}

@app.post("/sync_now")
async def sync_now():
    sync_database()
    # Return the current time so the frontend can update immediately
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    return {"status": f"AI Memory Updated Successfully! ({now})"}


################################
# return the universities as JSON
################################
@app.get("/institutions")
def get_institutions():
    import os
    import pandas as pd
    import re

    folder = "csv_institutions"

    if not os.path.exists(folder):
        return {"error": "csv_institutions folder not found", "data": []}

    csv_files = [f for f in os.listdir(folder) if f.endswith(".csv")]
    if not csv_files:
        return {"error": "No CSV files found", "data": []}

    file_path = os.path.join(folder, csv_files[0])

    try:
        df = pd.read_csv(file_path, encoding="utf-16", sep="\t")
    except Exception as e:
        return {"error": f"Failed to read CSV: {str(e)}", "data": []}

    name_candidates = ["Name", "Name translated", "Institution Name", "Partner Name"]
    lat_candidates = ["Latitude", "Lat", "GPS Latitude", "Latitude (WGS84)", "Geo Latitude"]
    lng_candidates = ["Longitude", "Lng", "GPS Longitude", "Longitude (WGS84)", "Geo Longitude"]
    country_candidates = ["Country", "Parent Institution: Country"]

    name_col = next((c for c in name_candidates if c in df.columns), None)
    lat_col = next((c for c in lat_candidates if c in df.columns), None)
    lng_col = next((c for c in lng_candidates if c in df.columns), None)
    country_col = next((c for c in country_candidates if c in df.columns), None)

    def clean_coord(value):
        if pd.isna(value):
            return None

        value = str(value)

        # Normalize unicode minus / dashes and non-breaking spaces
        value = value.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
        value = value.replace("\u00A0", " ")

        # Remove leading comment slashes
        value = value.lstrip("/")

        # Replace comma decimal if present
        if "," in value and "." not in value:
            value = value.replace(",", ".")

        # Keep only digits, dot, +, -
        value = re.sub(r"[^\d\.\-\+]", "", value)

        try:
            return float(value)
        except:
            return None

    cleaned_rows = []

    for _, row in df.iterrows():
        name = row.get(name_col)

        # Prefer Country; if empty/NaN, fall back to Country.1
        country = row.get(country_col) if country_col else ""
        if (not country or str(country).strip() == "" or str(country).lower() == "nan") and "Country.1" in df.columns:
            country = row.get("Country.1", "")

        lat = clean_coord(row.get(lat_col))
        lng = clean_coord(row.get(lng_col))

        # Skip empty coordinates
        if lat is None or lng is None:
            continue

        # Skip 0,0
        if lat == 0 and lng == 0:
            continue

        # Auto-detect swapped coordinates
        if abs(lat) > 90 and abs(lng) <= 180:
            lat, lng = lng, lat
        elif abs(lng) > 180 and abs(lat) <= 90:
            lat, lng = lng, lat

        # Skip garbage values
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            continue

        cleaned_rows.append({
            "Name": name,
            "Latitude": lat,
            "Longitude": lng
        })

    return cleaned_rows
