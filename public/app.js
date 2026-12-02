const state = {
  slides: [],        // { file, caption, url (local object URL) }
  connected: false,
  jobId: null,
  pollTimer: null,
  running: false,
};

const dropEl = document.getElementById('drop');
const fileInput = document.getElementById('fileInput');
const browseBtn = document.getElementById('browse');
const listEl = document.getElementById('slides');
const runBtn = document.getElementById('run');
const statusEl = document.getElementById('status');
const bannerEl = document.getElementById('banner');
const connectBtn = document.getElementById('connectBtn');
const progressEl = document.getElementById('progress');
const progressTitle = document.getElementById('progressTitle');
const chipsEl = document.getElementById('chips');
const zcheckEl = document.getElementById('zcheck');
const zcheckImg = document.getElementById('zcheckImg');
const approveBtn = document.getElementById('approve');
const abortBtn = document.getElementById('abort');
const resultEl = document.getElementById('result');
const resultLinks = document.getElementById('resultLinks');
const downloadLink = document.getElementById('download');

// --- Canva connection ----------------------------------------------- //
async function checkConnection() {
  try {
    const j = await (await fetch('/api/canva/status')).json();
    state.connected = !!j.connected;
  } catch {
    state.connected = false;
  }
  bannerEl.hidden = state.connected;
}

// --- Slide editor ---------------------------------------------------- //
browseBtn.addEventListener('click', () => fileInput.click());
fileInput.addEventListener('change', () => addFiles(fileInput.files));
dropEl.addEventListener('dragover', e => { e.preventDefault(); dropEl.classList.add('dragover'); });
dropEl.addEventListener('dragleave', () => dropEl.classList.remove('dragover'));
dropEl.addEventListener('drop', e => {
  e.preventDefault();
  dropEl.classList.remove('dragover');
  addFiles(e.dataTransfer.files);
});

function addFiles(fileList) {
  const imgs = [...fileList].filter(f => f.type.startsWith('image/'));
  for (const f of imgs) {
    state.slides.push({ file: f, caption: '', url: URL.createObjectURL(f) });
  }
  render();
}

function render() {
  listEl.innerHTML = '';
  state.slides.forEach((slide, i) => listEl.appendChild(card(slide, i)));
  runBtn.disabled = state.slides.length === 0 || state.running;
}

function card(slide, index) {
  const li = document.createElement('li');
  li.className = 'card';
  li.draggable = true;
  li.innerHTML = `
    <span class="order">${index + 1}</span>
    <img src="${slide.url}" alt="slide ${index + 1}">
    <div class="meta">
      <input type="text" class="text" placeholder="Optional caption">
      <button type="button" class="remove">Remove</button>
    </div>`;
  li.querySelector('.text').value = slide.caption;
  li.querySelector('.text').addEventListener('input', e => { slide.caption = e.target.value; });
  li.querySelector('.remove').addEventListener('click', () => {
    state.slides.splice(index, 1);
    render();
  });
  li.addEventListener('dragstart', e => {
    e.dataTransfer.setData('text/plain', String(index));
    li.classList.add('dragging');
  });
  li.addEventListener('dragend', () => li.classList.remove('dragging'));
  li.addEventListener('dragover', e => e.preventDefault());
  li.addEventListener('drop', e => {
    e.preventDefault();
    const from = Number(e.dataTransfer.getData('text/plain'));
    if (from === index) return;
    const [moved] = state.slides.splice(from, 1);
    state.slides.splice(index, 0, moved);
    render();
  });
  return li;
}

// --- Run pipeline ---------------------------------------------------- //
runBtn.addEventListener('click', async () => {
  if (!state.connected) {
    setStatus('Connect Canva first.', true);
    return;
  }
  if (state.running) return;
  state.running = true;
  render();
  setStatus('Uploading images…');
  try {
    const imageUrls = [];
    for (let i = 0; i < state.slides.length; i++) {
      const s = state.slides[i];
      setStatus(`Uploading image ${i + 1} of ${state.slides.length}…`);
      const presign = await fetch('/api/upload/presign', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          filename: s.file.name || `slide_${i + 1}.png`,
          content_type: s.file.type || 'image/png',
        }),
      });
      if (!presign.ok) throw new Error(`presign failed for slide ${i + 1}`);
      const { upload_url, public_url } = await presign.json();
      const put = await fetch(upload_url, {
        method: 'PUT',
        headers: { 'Content-Type': s.file.type || 'image/png' },
        body: s.file,
      });
      if (!put.ok) throw new Error(`upload failed for slide ${i + 1}`);
      imageUrls.push(public_url);
    }

    setStatus('Creating job…');
    const slides = state.slides.map((s, i) => ({
      image_url: imageUrls[i],
      caption: s.caption.trim(),
    }));
    const res = await fetch('/api/jobs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ slides }),
    });
    if (!res.ok) throw new Error(await errorMessage(res));
    const { job_id } = await res.json();
    startPolling(job_id);
  } catch (err) {
    state.running = false;
    render();
    setStatus(`Error: ${err.message}`, true);
  }
});

// --- Job polling ----------------------------------------------------- //
function startPolling(jobId) {
  state.jobId = jobId;
  progressEl.hidden = false;
  zcheckEl.hidden = true;
  resultEl.hidden = true;
  setStatus('');
  poll();
  state.pollTimer = setInterval(poll, 2000);
}

async function poll() {
  if (!state.jobId) return;
  let job;
  try {
    const res = await fetch(`/api/jobs/${state.jobId}`);
    if (!res.ok) throw new Error('job not found');
    job = await res.json();
  } catch (err) {
    setStatus(`Error: ${err.message}`, true);
    return;
  }

  progressTitle.textContent = jobTitle(job);
  renderChips(job.slides || []);

  if (job.status === 'awaiting_zcheck') {
    showZcheck(job);
  } else if (job.status === 'done') {
    stopPolling();
    showResult(job);
  } else if (job.status === 'failed') {
    stopPolling();
    setStatus(`Failed: ${job.error || 'unknown error'}`, true);
  } else if (job.status === 'aborted') {
    stopPolling();
    setStatus('Aborted.', true);
  }
}

function jobTitle(job) {
  const step = job.current_step;
  if (step === 'init') return 'Preparing the template…';
  if (step === 'slide') return `Building slide ${job.current_slide || ''}…`;
  if (step === 'finalize') return 'Zipping your posts…';
  return `Status: ${job.status}`;
}

function renderChips(slides) {
  chipsEl.innerHTML = '';
  slides.forEach((s, i) => {
    const li = document.createElement('li');
    li.className = `chip ${s.status}`;
    li.textContent = s.status === 'done' ? `Slide ${i + 1} ✓` : `Slide ${i + 1}`;
    if (s.status === 'failed') li.title = s.error || 'failed';
    chipsEl.appendChild(li);
  });
}

function showZcheck(job) {
  const zc = job.zcheck || {};
  zcheckEl.hidden = false;
  zcheckImg.src = zc.png_url || '';
}

approveBtn.addEventListener('click', () => decide('approve'));
abortBtn.addEventListener('click', () => decide('abort'));

async function decide(decision) {
  approveBtn.disabled = true;
  abortBtn.disabled = true;
  zcheckEl.querySelector('p').textContent = decision === 'approve' ? 'Continuing…' : 'Aborting…';
  try {
    const res = await fetch(`/api/jobs/${state.jobId}/zcheck`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ decision }),
    });
    if (!res.ok) throw new Error(await errorMessage(res));
    if (decision === 'abort') {
      stopPolling();
      setStatus('Aborted.');
    } else {
      zcheckEl.hidden = true;
    }
  } catch (err) {
    approveBtn.disabled = false;
    abortBtn.disabled = false;
    setStatus(`Error: ${err.message}`, true);
  }
}

function showResult(job) {
  resultEl.hidden = false;
  downloadLink.href = job.result_url || '#';
  resultLinks.innerHTML = '';
  (job.slides || []).forEach((s, i) => {
    if (!s.png_url) return;
    const a = document.createElement('a');
    a.href = s.png_url;
    a.target = '_blank';
    a.rel = 'noopener';
    a.textContent = `Slide ${i + 1} PNG`;
    resultLinks.appendChild(a);
  });
}

function stopPolling() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = null;
  state.jobId = null;
  state.running = false;
  render();
}

// --- Helpers --------------------------------------------------------- //
async function errorMessage(res) {
  try {
    const j = await res.json();
    return j.error || `request failed (${res.status})`;
  } catch {
    return `request failed (${res.status})`;
  }
}

function setStatus(msg, isError) {
  statusEl.textContent = msg;
  statusEl.classList.toggle('error', !!isError);
}

checkConnection();
