'use strict';
window.IndoorPairing = (() => {
  const key = 'indoor.pairedSession.v1';
  let credential = '';
  try { credential = sessionStorage.getItem(key) || ''; } catch (_) {}
  async function post(action, data = {}) {
    const response = await fetch('/api/pair/' + action, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(data), cache: 'no-store', signal: AbortSignal.timeout(5000)
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Pairing failed.');
    return result;
  }
  function clear() {
    credential = '';
    try { sessionStorage.removeItem(key); } catch (_) {}
  }
  async function initialize() {
    const params = new URLSearchParams(location.hash.slice(1));
    if (!params.has('pair')) return credential;
    const code = params.get('pair');
    history.replaceState(history.state, '', location.pathname + location.search);
    clear();
    const result = await post('exchange', {code});
    credential = result.token;
    try { sessionStorage.setItem(key, credential); } catch (_) {}
    return credential;
  }
  function paint(canvas, matrix) {
    const scale = Math.max(4, Math.floor(288 / matrix.length));
    canvas.width = canvas.height = matrix.length * scale;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#fff';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = '#000';
    matrix.forEach((row, y) => row.forEach((dark, x) => {
      if (dark) ctx.fillRect(x * scale, y * scale, scale, scale);
    }));
  }
  function mount() {
    if (!['localhost', '127.0.0.1'].includes(location.hostname)) return;
    const button = document.getElementById('pair-launch');
    const dialog = document.getElementById('pair-dialog');
    const canvas = dialog.querySelector('canvas');
    const status = dialog.querySelector('.pair-status');
    const devices = dialog.querySelector('.pair-devices');
    const renewButton = dialog.querySelector('.pair-renew');
    let timer, expiry = 0, generation = 0, initialIds = new Set(), lastPoll = 0, polling = false;
    async function refreshDevices() {
      const data = await post('devices');
      devices.replaceChildren();
      for (const device of data.devices) {
        const row = document.createElement('div');
        row.className = 'pair-device';
        const text = document.createElement('span');
        text.textContent = device.label + ' · Connected ' + new Date(device.created * 1000).toLocaleTimeString() +
          ' · Last active ' + new Date(device.lastSeen * 1000).toLocaleTimeString();
        const revoke = document.createElement('button');
        revoke.type = 'button'; revoke.textContent = 'Disconnect';
        revoke.onclick = async () => {
          try { await post('revoke', {id: device.id}); await refreshDevices(); }
          catch (error) { status.textContent = error.message; }
        };
        row.append(text, revoke); devices.append(row);
      }
      if (!data.devices.length) devices.textContent = 'No paired devices.';
      return data.devices;
    }
    async function renew() {
      const current = ++generation;
      expiry = 0; canvas.hidden = true; renewButton.disabled = true;
      status.textContent = 'Generating QR code…';
      try {
        initialIds = new Set((await refreshDevices()).map(d => d.id));
        const result = await post('create');
        if (current !== generation || !dialog.open) return;
        paint(canvas, result.matrix);
        canvas.hidden = false; expiry = Date.now() + result.expiresIn * 1000;
        status.textContent = 'Expires in ' + result.expiresIn + 's';
      } catch (error) { if (current === generation) status.textContent = error.message; }
      finally { renewButton.disabled = false; }
    }
    button.hidden = false;
    button.onclick = () => {
      if (dialog.open) return;
      dialog.showModal(); renew();
      timer = setInterval(async () => {
        if (expiry) {
          const seconds = Math.max(0, Math.ceil((expiry - Date.now()) / 1000));
          status.textContent = seconds ? 'Expires in ' + seconds + 's' : 'QR expired. Generate a new one.';
          if (!seconds) { expiry = 0; canvas.hidden = true; }
        }
        if (!polling && Date.now() - lastPoll >= 3000) {
          polling = true; lastPoll = Date.now();
          const current = generation;
          try {
            const list = await refreshDevices();
            if (dialog.open && current === generation && expiry && list.some(d => !initialIds.has(d.id))) {
              expiry = 0; canvas.hidden = true; status.textContent = 'Device connected successfully.';
            }
          } catch (_) {} finally { polling = false; }
        }
      }, 1000);
    };
    dialog.querySelector('.pair-close').onclick = () => dialog.close();
    renewButton.onclick = renew;
    dialog.querySelector('.pair-revoke-all').onclick = async () => {
      try {
        await post('revoke-all'); generation++; expiry = 0; canvas.hidden = true;
        status.textContent = 'All devices disconnected.'; await refreshDevices();
      } catch (error) { status.textContent = error.message; }
    };
    dialog.addEventListener('close', () => { clearInterval(timer); generation++; expiry = 0; });
  }
  return {initialize, clear, token: () => credential, mount};
})();
