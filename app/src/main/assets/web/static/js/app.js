/* NST Cloud — local-first frontend */
(() => {
  'use strict';

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const state = {
    csrf: document.body.dataset.csrf || '',
    authenticated: false,
    profile: null,
    stats: null,
    currentPage: 'home',
    currentPath: '',
    files: [],
    folders: [],
    previewFile: null,
    pendingLoginId: null,
    layout: 'list',
    searchTimer: null,
  };

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, ch => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    })[ch]);
  }

  async function api(url, options = {}) {
    const opts = { ...options, headers: { ...(options.headers || {}) } };
    if (opts.body && !(opts.body instanceof FormData) && typeof opts.body !== 'string') {
      opts.body = JSON.stringify(opts.body);
    }
    if (opts.body && typeof opts.body === 'string') opts.headers['Content-Type'] ||= 'application/json';
    if (['POST', 'PUT', 'PATCH', 'DELETE'].includes((opts.method || 'GET').toUpperCase())) {
      opts.headers['X-CSRF-Token'] = state.csrf;
    }
    const response = await fetch(url, opts);
    const contentType = response.headers.get('content-type') || '';
    const data = contentType.includes('application/json') ? await response.json() : null;
    if (!response.ok) {
      if (response.status === 401) showLoginModal();
      throw new Error(data?.error || `Request failed (${response.status})`);
    }
    return data;
  }

  function toast(message, type = 'info') {
    const node = document.createElement('div');
    node.className = `toast ${type === 'error' ? 'error' : type === 'success' ? 'success' : ''}`;
    node.textContent = message;
    $('#toastStack').appendChild(node);
    window.setTimeout(() => node.remove(), 3600);
  }

  function setLoading(show, message = 'Connecting to Telegram…') {
    $('#loadingText').textContent = message;
    $('#loadingOverlay').hidden = !show;
  }

  function formatBytes(bytes) {
    let value = Math.max(0, Number(bytes) || 0);
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    for (const unit of units) {
      if (value < 1024 || unit === 'TB') return unit === 'B' ? `${Math.round(value)} B` : `${value.toFixed(1)} ${unit}`;
      value /= 1024;
    }
    return `${value.toFixed(1)} TB`;
  }

  function greetingText() {
    const hour = new Date().getHours();
    if (hour < 12) return 'Good morning';
    if (hour < 17) return 'Good afternoon';
    return 'Good evening';
  }

  function showLoginModal() {
    $('#accountChip').classList.remove('is-connected');
    $('#loginModal').hidden = false;
    $('#loginMessage').textContent = '';
    $('#loginMessage').className = 'modal-message';
    $('#loginStepPhone').hidden = false;
    $('#loginStepCode').hidden = true;
    $('#passwordField').hidden = true;
    $('#codeInput').value = '';
    $('#passwordInput').value = '';
    $('#sendCodeButton').disabled = false;
  }

  function showMessage(selector, message, success = false) {
    const el = $(selector);
    el.textContent = message;
    el.className = `modal-message${success ? ' success' : ''}`;
  }

  function openApiSettingsModal() {
    openGenericModal({
      eyebrow: 'This phone only · encrypted storage',
      title: 'Telegram API settings',
      body: `<p class="modal-body-copy">Enter the API ID and API Hash from your own Telegram developer account. These credentials stay on this phone and are encrypted with Android Keystore.</p>
        <label class="field-label" for="apiSettingsId">API ID</label>
        <input class="text-field" id="apiSettingsId" inputmode="numeric" placeholder="Example: 12345678" autocomplete="off">
        <label class="field-label" for="apiSettingsHash">API Hash</label>
        <input class="text-field" id="apiSettingsHash" type="password" placeholder="32-character API Hash" autocomplete="off">
        <p class="api-help-note">Never share your API Hash, Telegram login code, or 2-Step Verification password.</p>`,
      buttons: [
        { label: 'Cancel' },
        { label: 'Save credentials', primary: true, onClick: async () => {
          const apiId = $('#apiSettingsId')?.value.trim() || '';
          const apiHash = $('#apiSettingsHash')?.value.trim() || '';
          try {
            const result = await api('/api/config/telegram', { method: 'POST', body: { api_id: apiId, api_hash: apiHash } });
            toast(result.message || 'Telegram API settings saved.', 'success');
            await bootstrap();
          } catch (error) {
            toast(error.message, 'error');
            openApiSettingsModal();
          }
        } },
      ]
    });
  }

  function openGenericModal({ eyebrow = 'NST Cloud', title, body = '', buttons = [] }) {
    $('#actionModalEyebrow').textContent = eyebrow;
    $('#actionModalTitle').textContent = title;
    $('#actionModalBody').innerHTML = body;
    const actions = $('#actionModalActions');
    actions.innerHTML = '';
    for (const item of buttons) {
      const btn = document.createElement('button');
      btn.className = item.primary ? 'action-confirm' : 'action-cancel';
      btn.textContent = item.label;
      btn.addEventListener('click', async () => {
        if (item.close !== false) $('#actionModal').hidden = true;
        if (item.onClick) await item.onClick();
      });
      actions.appendChild(btn);
    }
    $('#actionModal').hidden = false;
  }

  function closeModals() {
    $$('.modal-backdrop').forEach(modal => { modal.hidden = true; });
  }

  function showProfileMenu() {
    const profile = state.profile || {};
    openGenericModal({
      eyebrow: 'Connected Telegram account',
      title: [profile.first_name, profile.last_name].filter(Boolean).join(' ') || 'Telegram account',
      body: `<p class="modal-body-copy">${profile.username ? '@' + escapeHtml(profile.username) + '<br>' : ''}${escapeHtml(profile.phone || '')}<br><span style="color:#a0a29a">ID: ${escapeHtml(profile.id || '')}</span></p><p class="modal-body-copy">Logging out removes this browser's active view. Removing the local account also deletes its encrypted session and local index; Telegram messages stay in Saved Messages.</p>`,
      buttons: [
        { label: 'Cancel' },
        { label: 'Log out', onClick: async () => { await api('/api/auth/logout', { method: 'POST', body: {} }); state.authenticated = false; state.profile = null; showLoginModal(); toast('Logged out from NST Cloud.'); } },
        { label: 'Remove local account', onClick: async () => { await api('/api/auth/remove-local', { method: 'POST', body: {} }); state.authenticated = false; state.profile = null; state.stats = null; showLoginModal(); toast('Local account removed. Telegram files are unchanged.', 'success'); } },
      ]
    });
  }

  function setProfile(profile) {
    state.profile = profile;
    $('#accountChip').classList.add('is-connected');
    const fullName = [profile.first_name, profile.last_name].filter(Boolean).join(' ') || 'Your cloud';
    $('#homeName').innerHTML = `${escapeHtml(fullName.split(' ')[0])}<span>${fullName.split(' ').length > 1 ? ' ' + escapeHtml(fullName.split(' ').slice(1).join(' ')) : ', connected.'}</span>`;
    $('#accountShort').textContent = profile.username ? `@${profile.username}` : (profile.phone || `ID ${profile.id}`);
    $('#cloudAccountLabel').textContent = profile.username ? `@${profile.username} · Saved Messages` : `${profile.phone || 'Telegram account'} · Saved Messages`;
    $('#avatarInitial').textContent = (profile.first_name || 'T').slice(0, 1).toUpperCase();
    const img = $('#avatarImage');
    img.hidden = false;
    img.src = `${profile.avatar_url}?v=${Date.now()}`;
    img.onerror = () => { img.hidden = true; };
  }

  function updateStats(stats) {
    state.stats = stats;
    $('#heroFiles').textContent = stats.files ?? 0;
    $('#heroFolders').textContent = stats.folders ?? 0;
    $('#folderCount').textContent = stats.folders ?? 0;
    $('#heroUsed').textContent = `${stats.used_label || '0 B'} used by NST Cloud`;
    $('#heroStoragePercent').textContent = 'App-managed storage';
    $('#heroProgress').style.width = `${Math.min(100, Number(stats.storage_percent) || 0)}%`;
    $('#cloudFiles').textContent = stats.files ?? 0;
    $('#cloudFolders').textContent = stats.folders ?? 0;
    $('#cloudUsed').textContent = stats.used_label || '0 B';
    $('#toolsUsed').textContent = stats.used_label || '0 B';
    $('#toolsFileCount').textContent = `${stats.files ?? 0} files`;
    $('#toolsProgress').style.width = `${Math.min(100, Number(stats.storage_percent) || 0)}%`;
    $('#toolsFileCount').textContent = `${stats.files ?? 0} files`;
    $('#connectedPill').innerHTML = '<i></i> Connected';
  }

  async function bootstrap() {
    try {
      const data = await api('/api/bootstrap');
      state.csrf = data.csrf_token || state.csrf;
      state.authenticated = data.authenticated;
      $('#greeting').textContent = greetingText();
      if (!data.api_configured) {
        showLoginModal();
        showMessage('#loginMessage', 'প্রথমবার ব্যবহার করার আগে Telegram API credentials সেট করুন।');
        openApiSettingsModal();
      } else if (!data.authenticated) {
        showLoginModal();
      } else {
        setProfile(data.profile);
        updateStats(data.stats || {});
        await loadHome();
      }
    } catch (error) {
      toast(error.message, 'error');
    }
  }

  function navigate(page) {
    if (!state.authenticated) { showLoginModal(); return; }
    state.currentPage = page;
    $$('.page').forEach(node => node.classList.toggle('active', node.dataset.page === page));
    $$('.nav-item').forEach(node => node.classList.toggle('selected', node.dataset.nav === page));
    if (page === 'home') loadHome();
    if (page === 'files') loadFiles(state.currentPath || '');
    if (page === 'cloud') refreshStats();
    if (page === 'tools') refreshStats();
    if (page === 'search') $('#globalSearchInput').focus();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function folderSvg() {
    return '<svg viewBox="0 0 64 54" aria-hidden="true"><path d="M5 12a8 8 0 0 1 8-8h13l7 8h18a9 9 0 0 1 9 9v22a8 8 0 0 1-8 8H13a8 8 0 0 1-8-8z"/><path d="M7 18h50" opacity=".25"/></svg>';
  }

  function renderFolderCard(folder, compact = false) {
    const name = folder.name || (folder.path || '').split('/').pop() || 'Folder';
    const path = folder.path || '';
    const countLabel = folder.file_count !== undefined ? `${folder.file_count} ${folder.file_count === 1 ? 'file' : 'files'}` : 'Open folder';
    return `<div class="folder-card" data-folder-path="${escapeHtml(path)}" role="button" tabindex="0">
      <div class="folder-symbol">${folderSvg()}</div>
      <div style="min-width:0;width:100%"><div class="folder-title">${escapeHtml(name)}</div><small class="folder-meta">${escapeHtml(countLabel)}</small></div>
      <button class="folder-menu" data-folder-menu="${escapeHtml(path)}" aria-label="Folder options">···</button>
    </div>`;
  }

  function fileIcon(file) {
    const mime = file.mime_type || '';
    if (mime.startsWith('image/')) return ['image', '▧'];
    if (mime.startsWith('video/')) return ['video', '▶'];
    if (mime.startsWith('audio/')) return ['audio', '♫'];
    if (mime === 'application/pdf' || file.extension === 'pdf') return ['pdf', 'PDF'];
    if (['zip', '7z', 'rar', 'tar', 'gz'].includes(file.extension)) return ['archive', '▣'];
    return ['document', '▤'];
  }

  function renderFileRow(file) {
    const [kind, glyph] = fileIcon(file);
    const folder = file.folder_path ? `${escapeHtml(file.folder_path)} · ` : '';
    const mimeType = file.mime_type || 'File';
    return `<div class="file-row" data-file-id="${file.id}">
      <button class="file-symbol ${kind}" data-preview-file="${file.id}" aria-label="Preview ${escapeHtml(file.name)}">${glyph}</button>
      <button class="file-info" data-preview-file="${file.id}" style="border:0;background:transparent;text-align:left;padding:0;cursor:pointer">
        <strong>${escapeHtml(file.name)}</strong><small>${folder}${escapeHtml(file.date_label || mimeType)}</small>
      </button>
      <span class="file-size">${escapeHtml(file.size_label || formatBytes(file.size))}</span>
      <button class="file-more" data-file-menu="${file.id}" aria-label="File options">⋮</button>
    </div>`;
  }

  async function loadHome() {
    if (!state.authenticated) return;
    try {
      const [root, stats] = await Promise.all([api('/api/list?path='), api('/api/bootstrap')]);
      updateStats(stats.stats || {});
      const grid = $('#homeFolderGrid');
      const cards = (root.folders || []).slice(0, 5).map(folder => renderFolderCard(folder)).join('');
      grid.innerHTML = cards + '<button class="new-folder-card" id="homeNewFolder"><span class="plus-circle">＋</span><span>New folder</span></button>';
      $('#homeNewFolder').addEventListener('click', () => createFolderDialog(''));
      const recent = await fetchRecentFiles();
      window.__lastFiles = recent;
      $('#recentFiles').innerHTML = recent.length ? recent.slice(0, 5).map(renderFileRow).join('') : '<div class="empty-state"><div class="empty-art">✦</div><strong>No files yet</strong><span>Upload your first file to Telegram Cloud.</span><button class="primary-pill" id="recentUpload">Upload files</button></div>';
      const uploadBtn = $('#recentUpload');
      if (uploadBtn) uploadBtn.addEventListener('click', () => pickFiles(''));
      if (!(root.folders || []).length) {
        grid.querySelector('.new-folder-card')?.classList.add('first-folder-card');
      }
      wireDynamicActions();
    } catch (error) { toast(error.message, 'error'); }
  }

  async function fetchRecentFiles() {
    const root = await api('/api/list?path=');
    return (root.files || []).sort((a, b) => (b.updated_at || '').localeCompare(a.updated_at || ''));
  }

  async function refreshStats() {
    try {
      const data = await api('/api/bootstrap');
      updateStats(data.stats || {});
    } catch (error) { toast(error.message, 'error'); }
  }

  async function loadFiles(path = '') {
    state.currentPath = path;
    try {
      const data = await api(`/api/list?path=${encodeURIComponent(path)}`);
      state.files = data.files || [];
      state.folders = data.folders || [];
      $('#filesTitle').textContent = path ? path.split('/').pop() : 'My files';
      $('#breadcrumbs').innerHTML = `<button data-breadcrumb="">Home</button>${(data.breadcrumbs || []).map(item => `<span>›</span><button data-breadcrumb="${escapeHtml(item.path)}" class="${item.path === path ? 'current' : ''}">${escapeHtml(item.name)}</button>`).join('')}`;
      $('#filesSummaryTitle').textContent = 'Folders';
      $('#filesSummaryCount').textContent = `${state.folders.length} ${state.folders.length === 1 ? 'folder' : 'folders'}`;
      $('#fileItemsCount').textContent = `${state.files.length} ${state.files.length === 1 ? 'file' : 'files'}`;
      $('#filesFolderGrid').innerHTML = state.folders.map(folder => renderFolderCard(folder)).join('');
      $('#allFiles').innerHTML = state.files.map(renderFileRow).join('');
      const isEmpty = !state.files.length && !state.folders.length;
      $('#filesEmpty').hidden = !isEmpty;
      $('#emptyUpload').onclick = () => pickFiles(state.currentPath);
      if (state.layout === 'grid') $('#allFiles').classList.add('grid-file-layout'); else $('#allFiles').classList.remove('grid-file-layout');
      wireDynamicActions();
    } catch (error) { toast(error.message, 'error'); }
  }

  function wireDynamicActions() {
    $$('[data-folder-path]').forEach(node => {
      if (node.dataset.bound) return;
      node.dataset.bound = '1';
      node.addEventListener('click', event => {
        if (event.target.closest('[data-folder-menu]')) return;
        navigate('files'); loadFiles(node.dataset.folderPath || '');
      });
      node.addEventListener('keydown', event => {
        if (event.key === 'Enter') { navigate('files'); loadFiles(node.dataset.folderPath || ''); }
      });
    });
    $$('[data-folder-menu]').forEach(node => {
      if (node.dataset.bound) return;
      node.dataset.bound = '1';
      node.addEventListener('click', event => {
        event.stopPropagation();
        const folder = state.folders.find(x => x.path === node.dataset.folderMenu) || { path: node.dataset.folderMenu, name: (node.dataset.folderMenu || '').split('/').pop() };
        showFolderActions(folder);
      });
    });
    $$('[data-preview-file]').forEach(node => {
      if (node.dataset.bound) return;
      node.dataset.bound = '1';
      node.addEventListener('click', () => {
        const file = findCurrentFile(node.dataset.previewFile);
        if (file) openPreview(file);
      });
    });
    $$('[data-file-menu]').forEach(node => {
      if (node.dataset.bound) return;
      node.dataset.bound = '1';
      node.addEventListener('click', () => {
        const file = findCurrentFile(node.dataset.fileMenu) || window.__lastFiles?.find(x => String(x.id) === node.dataset.fileMenu);
        if (file) showFileActions(file);
      });
    });
    $$('[data-breadcrumb]').forEach(node => {
      if (node.dataset.bound) return;
      node.dataset.bound = '1';
      node.addEventListener('click', () => loadFiles(node.dataset.breadcrumb || ''));
    });
  }

  function findCurrentFile(id) {
    const all = [...(state.files || []), ...(window.__lastFiles || [])];
    return all.find(file => String(file.id) === String(id));
  }

  function createFolderDialog(parentPath = state.currentPath || '') {
    openGenericModal({
      eyebrow: parentPath ? `Inside ${parentPath}` : 'Organize your cloud',
      title: 'Create new folder',
      body: '<label class="field-label" for="folderNameInput">Folder name</label><input class="text-field" id="folderNameInput" maxlength="140" placeholder="e.g. Photos 2026" autocomplete="off">',
      buttons: [
        { label: 'Cancel' },
        { label: 'Create folder', primary: true, onClick: async () => {
          const name = $('#folderNameInput')?.value || '';
          try {
            await api('/api/folders', { method: 'POST', body: { name, parent: parentPath } });
            toast('Folder created in Telegram Cloud.', 'success');
            await loadHome();
            if (state.currentPage === 'files') await loadFiles(parentPath);
            await refreshStats();
          } catch (error) { toast(error.message, 'error'); }
        } }
      ]
    });
    window.setTimeout(() => $('#folderNameInput')?.focus(), 80);
  }

  function showFolderActions(folder) {
    openGenericModal({
      eyebrow: 'Folder options', title: folder.name || 'Folder',
      body: `<p class="modal-body-copy">${escapeHtml(folder.path || '')}</p>`,
      buttons: [
        { label: 'Cancel' },
        { label: 'Rename', onClick: () => renameFolderDialog(folder) },
        { label: 'Delete folder', onClick: async () => {
          try { await api('/api/folders/delete', { method: 'POST', body: { path: folder.path } }); toast('Folder deleted.', 'success'); await loadHome(); await loadFiles(state.currentPath); await refreshStats(); }
          catch (error) { toast(error.message, 'error'); }
        } }
      ]
    });
  }

  function renameFolderDialog(folder) {
    openGenericModal({
      eyebrow: 'Rename folder', title: folder.name || 'Folder',
      body: `<label class="field-label" for="renameFolderInput">New folder name</label><input class="text-field" id="renameFolderInput" maxlength="140" value="${escapeHtml(folder.name || '')}">`,
      buttons: [ { label: 'Cancel' }, { label: 'Save changes', primary: true, onClick: async () => {
        try { await api('/api/folders/rename', { method: 'POST', body: { path: folder.path, name: $('#renameFolderInput').value } }); toast('Folder renamed.', 'success'); await loadHome(); await loadFiles(state.currentPath); await refreshStats(); }
        catch (error) { toast(error.message, 'error'); }
      } } ]
    });
    window.setTimeout(() => $('#renameFolderInput')?.focus(), 80);
  }

  function showFileActions(file) {
    openGenericModal({
      eyebrow: 'File options', title: file.name,
      body: `<p class="modal-body-copy">${escapeHtml(file.size_label || formatBytes(file.size))} · ${escapeHtml(file.mime_type || 'File')}<br>${escapeHtml(file.folder_path || 'Root')}</p>`,
      buttons: [
        { label: 'Close' },
        { label: 'Preview', onClick: () => openPreview(file) },
        { label: 'Rename', onClick: () => renameFileDialog(file) },
        { label: 'Move', onClick: () => moveFileDialog(file) },
        { label: 'Move to bin', onClick: async () => {
          try { await api(`/api/files/${file.id}/trash`, { method: 'POST', body: {} }); toast('Moved to Recycle Bin.', 'success'); await refreshCurrentPage(); }
          catch (error) { toast(error.message, 'error'); }
        } },
        { label: 'Delete permanently', onClick: async () => {
          openGenericModal({ eyebrow: 'Permanent delete', title: 'Delete this file?', body: '<p class="modal-body-copy">This removes the Telegram message from Saved Messages. NST Cloud cannot recover it afterwards.</p>', buttons: [ { label: 'Cancel' }, { label: 'Delete forever', primary: true, onClick: async () => { try { await api(`/api/files/${file.id}`, { method: 'DELETE' }); toast('File permanently deleted.', 'success'); await refreshCurrentPage(); } catch (error) { toast(error.message, 'error'); } } } ] });
        } },
      ]
    });
  }

  function renameFileDialog(file) {
    openGenericModal({
      eyebrow: 'Rename file', title: 'Edit file name',
      body: `<label class="field-label" for="renameFileInput">File name</label><input class="text-field" id="renameFileInput" maxlength="140" value="${escapeHtml(file.name)}">`,
      buttons: [ { label: 'Cancel' }, { label: 'Save', primary: true, onClick: async () => {
        try { await api(`/api/files/${file.id}/rename`, { method: 'POST', body: { name: $('#renameFileInput').value } }); toast('File renamed.', 'success'); await refreshCurrentPage(); }
        catch (error) { toast(error.message, 'error'); }
      } } ]
    });
    window.setTimeout(() => $('#renameFileInput')?.focus(), 80);
  }

  async function moveFileDialog(file) {
    let folders = [];
    try {
      const result = await api('/api/folders/all');
      folders = result.folders || [];
    } catch (_) { /* folder list can be empty */ }
    const html = `<label class="field-label" for="moveFileSelect">Destination folder</label><select class="text-field" id="moveFileSelect"><option value="">Root</option>${folders.map(f => `<option value="${escapeHtml(f.path)}" ${f.path === file.folder_path ? 'selected' : ''}>${escapeHtml(f.path)}</option>`).join('')}</select>`;
    openGenericModal({ eyebrow: 'Move file', title: file.name, body: html, buttons: [ { label: 'Cancel' }, { label: 'Move here', primary: true, onClick: async () => {
      try { await api(`/api/files/${file.id}/move`, { method: 'POST', body: { path: $('#moveFileSelect').value } }); toast('File moved.', 'success'); await refreshCurrentPage(); }
      catch (error) { toast(error.message, 'error'); }
    } } ] });
  }

  async function refreshCurrentPage() {
    await refreshStats();
    if (state.currentPage === 'files') await loadFiles(state.currentPath);
    else if (state.currentPage === 'home') await loadHome();
    else if (state.currentPage === 'tools') await openTrashTool(false);
  }

  function pickFiles(folder = '') {
    state.uploadFolder = folder;
    $('#filePicker').value = '';
    $('#filePicker').click();
  }

  async function uploadSelected() {
    const files = Array.from($('#filePicker').files || []);
    if (!files.length) return;
    const form = new FormData();
    files.forEach(file => form.append('files', file));
    form.append('folder', state.uploadFolder || '');
    setLoading(true, `Uploading ${files.length} ${files.length === 1 ? 'file' : 'files'} to Telegram…`);
    try {
      const result = await api('/api/upload', { method: 'POST', body: form });
      toast(result.message || 'Upload complete.', 'success');
      await refreshStats();
      if (state.currentPage === 'files') await loadFiles(state.currentPath);
      else await loadHome();
    } catch (error) { toast(error.message, 'error'); }
    finally { setLoading(false); $('#filePicker').value = ''; }
  }

  async function syncTelegram() {
    setLoading(true, 'Scanning Telegram Saved Messages…');
    try {
      const result = await api('/api/sync', { method: 'POST', body: {} });
      updateStats(result.stats || {});
      toast(`Recovery complete · ${result.files} files · ${result.folders} folders`, 'success');
      await loadHome();
      if (state.currentPage === 'files') await loadFiles(state.currentPath);
    } catch (error) { toast(error.message, 'error'); }
    finally { setLoading(false); }
  }

  function openPreview(file) {
    state.previewFile = file;
    $('#previewName').textContent = file.name;
    $('#previewMeta').textContent = `${file.size_label || formatBytes(file.size)} · ${file.mime_type || 'File'}`;
    const body = $('#previewBody');
    const url = `/api/files/${file.id}/preview`;
    const mime = file.mime_type || '';
    body.innerHTML = '';
    if (mime.startsWith('image/')) {
      const img = document.createElement('img'); img.alt = file.name; img.src = url; body.appendChild(img);
    } else if (mime.startsWith('video/')) {
      const video = document.createElement('video'); video.src = url; video.controls = true; video.autoplay = false; body.appendChild(video);
    } else if (mime.startsWith('audio/')) {
      const audio = document.createElement('audio'); audio.src = url; audio.controls = true; body.appendChild(audio);
    } else if (mime === 'application/pdf' || file.extension === 'pdf') {
      const iframe = document.createElement('iframe'); iframe.src = url; iframe.title = file.name; body.appendChild(iframe);
    } else if (mime.startsWith('text/')) {
      const frame = document.createElement('iframe'); frame.src = url; frame.title = file.name; body.appendChild(frame);
    } else {
      body.innerHTML = `<div class="empty-state"><div class="empty-art">▤</div><strong>Preview is not available</strong><span>This file type can still be downloaded.</span></div>`;
    }
    $('#previewDownload').onclick = () => {
      const a = document.createElement('a'); a.href = `/api/files/${file.id}/download`; a.download = file.name; document.body.appendChild(a); a.click(); a.remove();
    };
    $('#previewModal').hidden = false;
  }

  async function searchNow(query) {
    if (!query.trim()) {
      $('#searchResultsLabel').textContent = 'Start typing to search';
      $('#searchFolders').innerHTML = ''; $('#searchFiles').innerHTML = ''; $('#searchEmpty').hidden = true;
      return;
    }
    try {
      const result = await api(`/api/search?q=${encodeURIComponent(query)}`);
      const files = result.files || []; const folders = result.folders || [];
      $('#searchResultsLabel').textContent = `${files.length} files · ${folders.length} folders found`;
      $('#searchFolders').innerHTML = folders.map(renderFolderCard).join('');
      $('#searchFiles').innerHTML = files.map(renderFileRow).join('');
      window.__lastFiles = files;
      $('#searchEmpty').hidden = Boolean(files.length || folders.length);
      wireDynamicActions();
    } catch (error) { toast(error.message, 'error'); }
  }

  async function openLargestTool() {
    try {
      const result = await api('/api/tools/largest');
      window.__lastFiles = result.files || [];
      const html = result.files?.length ? `<div class="file-list">${result.files.map(renderFileRow).join('')}</div>` : '<p class="modal-body-copy">No files are stored yet.</p>';
      openGenericModal({ eyebrow: 'Storage analyzer', title: 'Largest files', body: html, buttons: [{ label: 'Done' }] });
      wireDynamicActions();
    } catch (error) { toast(error.message, 'error'); }
  }

  async function openDuplicatesTool() {
    try {
      const result = await api('/api/tools/duplicates');
      const groups = result.groups || [];
      const html = groups.length ? groups.map(group => `<div style="padding:12px 0;border-bottom:1px solid #eff0eb"><strong style="font-size:13px">${group.copies} identical copies</strong><p class="modal-body-copy">${formatBytes(group.total_bytes)} total · SHA-256 ${escapeHtml(group.sha256.slice(0, 12))}…</p>${group.files.map(renderFileRow).join('')}</div>`).join('') : '<p class="modal-body-copy">No duplicate files were found. Duplicate checking uses SHA-256 hashes created during upload.</p>';
      window.__lastFiles = groups.flatMap(g => g.files || []);
      openGenericModal({ eyebrow: 'Clean up', title: 'Duplicates', body: html, buttons: [{ label: 'Done' }] });
      wireDynamicActions();
    } catch (error) { toast(error.message, 'error'); }
  }

  async function openTrashTool(showModal = true) {
    try {
      const result = await api('/api/trash');
      const files = result.files || [];
      window.__lastFiles = files;
      const html = files.length ? `<div class="file-list">${files.map(file => `<div class="file-row"><span class="file-symbol">▤</span><span class="file-info"><strong>${escapeHtml(file.name)}</strong><small>${escapeHtml(file.size_label)}</small></span><button class="file-more" data-restore="${file.id}" aria-label="Restore">↶</button><button class="file-more" data-delete-forever="${file.id}" aria-label="Delete permanently">×</button></div>`).join('')}</div>` : '<p class="modal-body-copy">Recycle Bin is empty.</p>';
      if (showModal) openGenericModal({ eyebrow: 'Clean up', title: 'Recycle bin', body: html, buttons: [{ label: 'Done' }] });
      $$('[data-restore]').forEach(button => button.addEventListener('click', async () => {
        try { await api(`/api/files/${button.dataset.restore}/restore`, { method: 'POST', body: {} }); toast('File restored.', 'success'); await openTrashTool(true); await refreshStats(); }
        catch (error) { toast(error.message, 'error'); }
      }));
      $$('[data-delete-forever]').forEach(button => button.addEventListener('click', async () => {
        try { await api(`/api/files/${button.dataset.deleteForever}`, { method: 'DELETE' }); toast('File permanently deleted.', 'success'); await openTrashTool(true); await refreshStats(); }
        catch (error) { toast(error.message, 'error'); }
      }));
    } catch (error) { toast(error.message, 'error'); }
  }

  // Login flow
  $('#sendCodeButton').addEventListener('click', async () => {
    const phone = $('#phoneInput').value.trim();
    $('#sendCodeButton').disabled = true;
    showMessage('#loginMessage', 'Connecting to Telegram…');
    try {
      const result = await api('/api/auth/start', { method: 'POST', body: { phone } });
      state.pendingLoginId = result.login_id;
      $('#loginStepPhone').hidden = true;
      $('#loginStepCode').hidden = false;
      showMessage('#loginMessage', result.message, true);
      $('#codeInput').focus();
    } catch (error) {
      showMessage('#loginMessage', error.message);
      $('#sendCodeButton').disabled = false;
    }
  });

  $('#verifyCodeButton').addEventListener('click', async () => {
    const code = $('#codeInput').value.trim();
    const password = $('#passwordInput').value;
    $('#verifyCodeButton').disabled = true;
    showMessage('#loginMessage', 'Verifying your Telegram account…');
    try {
      const result = await api('/api/auth/verify', { method: 'POST', body: { login_id: state.pendingLoginId, code, password } });
      if (result.need_password) {
        $('#passwordField').hidden = false;
        showMessage('#loginMessage', result.message, true);
        $('#passwordInput').focus();
      } else if (result.authenticated) {
        $('#loginModal').hidden = true;
        const boot = await api('/api/bootstrap');
        state.authenticated = true; state.csrf = boot.csrf_token || state.csrf;
        setProfile(boot.profile); updateStats(boot.stats || {}); await loadHome();
        toast('Telegram account connected successfully.', 'success');
        // On a fresh local install, rebuild the local index from the Telegram markers.
        if (!(boot.stats?.files || boot.stats?.folders)) await syncTelegram();
      }
    } catch (error) { showMessage('#loginMessage', error.message); }
    finally { $('#verifyCodeButton').disabled = false; }
  });

  $('#backToPhone').addEventListener('click', () => {
    state.pendingLoginId = null;
    $('#loginStepPhone').hidden = false; $('#loginStepCode').hidden = true;
    $('#passwordField').hidden = true; $('#sendCodeButton').disabled = false;
    showMessage('#loginMessage', '');
  });

  // Main navigation and toolbar
  $$('.nav-item').forEach(button => button.addEventListener('click', () => navigate(button.dataset.nav)));
  $('#headerSearch').addEventListener('click', () => navigate('search'));
  $('#headerSettings').addEventListener('click', openApiSettingsModal);
  $('#apiSettingsButton').addEventListener('click', openApiSettingsModal);
  $('#homeSearch').addEventListener('click', () => navigate('search'));
  $('#fileSearchButton').addEventListener('click', () => navigate('search'));
  $('#profileButton').addEventListener('click', () => state.authenticated ? showProfileMenu() : showLoginModal());
  $('#headerSync').addEventListener('click', syncTelegram);
  $('#heroSync').addEventListener('click', syncTelegram);
  $('#cloudSync').addEventListener('click', syncTelegram);
  $('#syncTool').addEventListener('click', syncTelegram);
  $('#analyzerRefresh').addEventListener('click', refreshStats);
  $('#heroUpload').addEventListener('click', () => pickFiles(''));
  $('#heroFolder').addEventListener('click', () => createFolderDialog(''));
  $('#filesUpload').addEventListener('click', () => pickFiles(state.currentPath));
  $('#filesNewFolder').addEventListener('click', () => createFolderDialog(state.currentPath));
  $('#seeAllFolders').addEventListener('click', () => navigate('files'));
  $('#seeAllFiles').addEventListener('click', () => navigate('files'));
  $('#toggleLayout').addEventListener('click', () => {
    state.layout = state.layout === 'list' ? 'grid' : 'list';
    $('#allFiles').classList.toggle('grid-file-layout', state.layout === 'grid');
  });
  $('#filePicker').addEventListener('change', uploadSelected);
  $('#globalSearchInput').addEventListener('input', event => {
    window.clearTimeout(state.searchTimer);
    const value = event.target.value;
    state.searchTimer = window.setTimeout(() => searchNow(value), 250);
  });
  $('#globalSearchInput').addEventListener('keydown', event => { if (event.key === 'Escape') event.target.value = ''; });
  $('#largestTool').addEventListener('click', openLargestTool);
  $('#duplicatesTool').addEventListener('click', openDuplicatesTool);
  $('#trashTool').addEventListener('click', () => openTrashTool(true));
  $('#downloadsTool').addEventListener('click', () => openGenericModal({ eyebrow: 'Downloads', title: 'Temporary downloads', body: '<p class="modal-body-copy">NST Cloud streams downloaded files through a temporary local file and removes that temporary copy after the browser finishes the response. It does not keep a permanent local download library.</p>', buttons: [{ label: 'Got it' }] }));
  $('#previewDownload').addEventListener('click', () => {});
  $$('[data-close-modal]').forEach(button => button.addEventListener('click', () => { button.closest('.modal-backdrop').hidden = true; }));
  $$('.modal-backdrop').forEach(backdrop => backdrop.addEventListener('click', event => { if (event.target === backdrop) backdrop.hidden = true; }));
  document.addEventListener('keydown', event => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') { event.preventDefault(); navigate('search'); }
    if (event.key === 'Escape') closeModals();
  });

  bootstrap();
})();
