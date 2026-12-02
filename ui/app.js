const state = { slides: [] }; // { file, text, url }

const dropEl = document.getElementById('drop');
const fileInput = document.getElementById('fileInput');
const browseBtn = document.getElementById('browse');
const listEl = document.getElementById('slides');
const saveBtn = document.getElementById('save');
const downloadLink = document.getElementById('download');
const statusEl = document.getElementById('status');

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
    state.slides.push({ file: f, text: '', url: URL.createObjectURL(f) });
  }
  render();
}

function render() {
  listEl.innerHTML = '';
  state.slides.forEach((slide, i) => listEl.appendChild(card(slide, i)));
  saveBtn.disabled = state.slides.length === 0;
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
  li.querySelector('.text').value = slide.text;
  li.querySelector('.text').addEventListener('input', e => { slide.text = e.target.value; });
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

saveBtn.addEventListener('click', async () => {
  saveBtn.disabled = true;
  setStatus('Saving...');
  try {
    const names = [];
    for (let i = 0; i < state.slides.length; i++) {
      const s = state.slides[i];
      const res = await fetch('/api/upload', {
        method: 'POST',
        headers: { 'Content-Type': s.file.type },
        body: s.file
      });
      if (!res.ok) throw new Error(`upload failed for slide ${i + 1}`);
      names.push((await res.json()).name);
    }
    const manifest = {
      slides: state.slides.map((s, i) => ({ image: names[i], text: s.text.trim() || null }))
    };
    const res = await fetch('/api/manifest', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(manifest)
    });
    if (!res.ok) throw new Error('failed to save manifest');
    setStatus(`Saved ${names.length} slide(s).`);
    checkStatus();
  } catch (err) {
    setStatus(`Error: ${err.message}`, true);
  } finally {
    saveBtn.disabled = state.slides.length === 0;
  }
});

async function checkStatus() {
  try {
    const j = await (await fetch('/api/status')).json();
    downloadLink.hidden = !j.zipExists;
  } catch { /* server not reachable */ }
}
checkStatus();

function setStatus(msg, isError) {
  statusEl.textContent = msg;
  statusEl.classList.toggle('error', !!isError);
}
