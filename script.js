let map;
let dotInterval = null;
let currentDotsId = null;

/**
 * Starts the animated dots while waiting for a response.
 * @param {string} dotsId
 */
function startDots(dotsId) {
  currentDotsId = dotsId;
  let count = 0;

  dotInterval = setInterval(() => {
    const dots = document.getElementById(dotsId);
    if (!dots) return;

    count = (count + 1) % 4;
    dots.textContent = '.'.repeat(count);
  }, 400);
}

/**
 * Stops the animated dots.
 */
function stopDots() {
  clearInterval(dotInterval);

  if (currentDotsId) {
    const dots = document.getElementById(currentDotsId);
    if (dots) dots.textContent = '';
  }

  currentDotsId = null;
}

// -----------------------------------------------------------------------------
// SEND MESSAGE (STREAMING + MARKDOWN)
// -----------------------------------------------------------------------------

/**
 * Sends a chat message and streams the AI response.
 */
async function sendMessage() {
  const inputBox = document.getElementById('userInput');
  const chatWindow = document.getElementById('chatWindow');
  const message = inputBox.value.trim();

  if (!message) return;

  chatWindow.innerHTML += `
    <div style="margin-bottom: 10px;">
      <strong>You:</strong> ${message}
    </div>
  `;

  inputBox.value = '';
  chatWindow.scrollTop = chatWindow.scrollHeight;

  const aiMessageId = `ai_${Date.now()}`;
  const dotsId = `dots_${aiMessageId}`;

  chatWindow.innerHTML += `
    <div id="${aiMessageId}" style="margin-bottom: 10px;">
      <strong>AI:</strong> <span id="${dotsId}"></span>
    </div>
  `;

  startDots(dotsId);

  let fullResponse = '';

  try {
    const response = await fetch(
      `/chat_stream?message=${encodeURIComponent(message)}`
    );

    if (!response.ok) throw new Error('Backend Error');

    const reader = response.body.getReader();
    const decoder = new TextDecoder();

    stopDots();
    const aiContainer = document.getElementById(aiMessageId);

    while (true) {
      const {value, done} = await reader.read();
      if (done) break;

      const chunk = decoder.decode(value);
      fullResponse += chunk;

      if (window.marked) {
        aiContainer.innerHTML =
          `<strong>AI:</strong> ` + marked.parse(fullResponse);
      } else {
        aiContainer.innerHTML += chunk;
      }

      chatWindow.scrollTop = chatWindow.scrollHeight;
    }
  } catch (err) {
    stopDots();
    document.getElementById(aiMessageId).innerHTML =
      '<strong>AI:</strong> Error contacting backend.';
  }
}

// -----------------------------------------------------------------------------
// FILE UPLOAD HANDLER
// -----------------------------------------------------------------------------

/**
 * Uploads CSV, PDF, or Notes file.
 * @param {string} type
 */
async function uploadFile(type) {
  const inputId =
    type === 'csv'
      ? 'csvFile'
      : type === 'pdf'
      ? 'pdfFile'
      : 'notesFile';

  const statusId = `${type}Status`;
  const fileInput = document.getElementById(inputId);
  const statusElement = document.getElementById(statusId);

  if (!fileInput.files || !fileInput.files[0]) {
    alert('Please select a file first!');
    return;
  }

  const formData = new FormData();
  formData.append('file', fileInput.files[0]);

  if (statusElement) {
    statusElement.innerText = 'Uploading to server...';
    statusElement.style.color = 'blue';
  }

  try {
    const response = await fetch(`/upload_${type}`, {
      method: 'POST',
      body: formData,
    });

    const result = await response.json();
    fileInput.value = '';

    if (statusElement) {
      statusElement.innerText = `✓ ${result.status}`;
      statusElement.style.color = 'green';
    }
  } catch (e) {
    if (statusElement) {
      statusElement.innerText = '✗ Upload failed.';
      statusElement.style.color = 'red';
    }
  }
}

// -----------------------------------------------------------------------------
// SYNC DATABASE
// -----------------------------------------------------------------------------

/**
 * Triggers backend sync.
 */
async function triggerSync() {
  const syncStatus = document.getElementById('syncStatus');
  const syncBtn = document.getElementById('syncBtn');

  if (syncStatus) {
    syncStatus.innerText =
      'Syncing files... AI is indexing. This may take a few minutes.';
    syncStatus.style.color = 'blue';
  }

  syncBtn.disabled = true;

  try {
    const response = await fetch('/sync_now', {
      method: 'POST',
      signal: AbortSignal.timeout(1800000),
    });

    const result = await response.json();

    syncStatus.innerText = `✓ ${result.status}`;
    syncStatus.style.color = 'green';

    alert('Success: Database is up to date!');
  } catch (e) {
    syncStatus.innerText =
      '✗ Sync timed out or failed. Check backend logs.';
    syncStatus.style.color = 'red';
  } finally {
    syncBtn.disabled = false;
  }
}

// -----------------------------------------------------------------------------
// ENTER KEY HANDLER
// -----------------------------------------------------------------------------

document
  .getElementById('userInput')
  .addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

// -----------------------------------------------------------------------------
// FILE UPLOAD SHORTCUTS
// -----------------------------------------------------------------------------

function uploadCSV() {
  uploadFile('csv');
}

function uploadNotes() {
  uploadFile('notes');
}

function uploadPDF() {
  uploadFile('pdf');
}

// -----------------------------------------------------------------------------
// SYNC STATUS ON LOAD
// -----------------------------------------------------------------------------

window.addEventListener('DOMContentLoaded', async () => {
  const syncStatus = document.getElementById('syncStatus');

  try {
    const response = await fetch('/sync_status');
    const result = await response.json();

    if (syncStatus) {
      syncStatus.innerText = result.status;
      syncStatus.style.color = result.status.includes('Not yet')
        ? 'red'
        : 'green';
    }
  } catch (e) {
    console.log('Could not fetch sync status.');
  }
});

// -----------------------------------------------------------------------------
// LOAD UNIVERSITIES ON MAP
// -----------------------------------------------------------------------------

/**
 * Loads institutions onto the Leaflet map.
 */
async function loadInstitutionsOnMap() {
  try {
    const response = await fetch('/institutions');
    const data = await response.json();

    if (!Array.isArray(data)) {
      console.error('Institutions API returned invalid data:', data);
      return;
    }

    data.forEach((inst) => {
      const lat = parseFloat(inst.Latitude);
      const lng = parseFloat(inst.Longitude);
      const name =
        inst.Name || inst['Name translated'] || 'Unknown';

      if (!isNaN(lat) && !isNaN(lng)) {
        L.marker([lat, lng])
          .addTo(window.map)
          .bindPopup(`<strong>${name}</strong>`);
      }
    });

    console.log('Institutions loaded:', data.length);
  } catch (err) {
    console.error('Error loading institutions:', err);
  }
}
