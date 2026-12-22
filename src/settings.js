const $ = selector => document.querySelector(selector);
const STORAGE = 'easytrip-api-key';
let key = null;
try { key = localStorage.getItem(STORAGE); } catch { /* stockage bloqué : la clé vaudra pour cette visite */ }

function remember(value) {
  key = value;
  try { if (value) localStorage.setItem(STORAGE, value); else localStorage.removeItem(STORAGE); } catch { /* idem */ }
}

function showError(text) { $('#error').textContent = text; $('#error').hidden = !text; }

function render(data) {
  $('#no-key').hidden = Boolean(key); $('#has-key').hidden = !key;
  $('#key').value = key || '';
  $('#usage-text').textContent = data ? `${data.usage.used} appel${data.usage.used > 1 ? 's' : ''} sur ${data.usage.limit} aujourd’hui` : '';
  $('#usage').hidden = !data;
  if (data) { $('#usage').max = data.usage.limit; $('#usage').value = data.usage.used; }
  $('#temporary').hidden = !data || data.permanent;
  const tomorrow = new Date(); tomorrow.setDate(tomorrow.getDate() + 1);
  const day = `${tomorrow.getFullYear()}-${String(tomorrow.getMonth() + 1).padStart(2, '0')}-${String(tomorrow.getDate()).padStart(2, '0')}`;
  document.querySelectorAll('[data-path]').forEach(node => {
    node.textContent = `curl -H "Authorization: Bearer ${key || 'VOTRE_CLE'}" "${location.origin}${node.dataset.path.replace('DEMAIN', day)}"`;
  });
}

async function call(action) {
  const buttons = [$('#create'), $('#revoke')]; buttons.forEach(button => { button.disabled = true; });
  showError('');
  try {
    const headers = { 'Content-Type': 'application/json' };
    if (key && action !== 'create') headers.Authorization = `Bearer ${key}`;
    const response = await fetch('/api/keys', { method: 'POST', headers, body: JSON.stringify({ action }) });
    const data = await response.json();
    if (response.status === 401) {
      remember(null); render();
      if (action !== 'revoke') showError('Votre ancienne clé n’existe plus sur le serveur. Créez-en une nouvelle.');
    } else if (!response.ok) throw new Error(data.error);
    else if (data.revoked) { remember(null); render(); }
    else { if (data.key) remember(data.key); render(data); }
  } catch (problem) {
    showError(problem instanceof TypeError || !problem.message ? 'Le serveur ne répond pas. Réessayez dans un instant.' : problem.message);
  }
  buttons.forEach(button => { button.disabled = false; });
}

$('#create').addEventListener('click', () => call('create'));
$('#revoke').addEventListener('click', () => {
  if (confirm('Supprimer cette clé ? Les programmes qui l’utilisent ne marcheront plus.')) call('revoke');
});
document.querySelectorAll('[data-copy]').forEach(button => button.addEventListener('click', async () => {
  const source = document.getElementById(button.dataset.copy);
  try { await navigator.clipboard.writeText(source.value ?? source.textContent); button.textContent = 'Copié'; } catch { button.textContent = 'Copie bloquée'; }
  setTimeout(() => { button.textContent = 'Copier'; }, 2000);
}));

render();
if (key) call('status');
