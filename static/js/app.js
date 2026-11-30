/* Native browser APIs only. Authentication and sessions always belong to Django. */
(() => {
  'use strict';

  document.querySelectorAll('[data-password-toggle]').forEach(button => {
    button.addEventListener('click', () => {
      const input = button.closest('.input-wrap').querySelector('input');
      const visible = input.type === 'password';
      input.type = visible ? 'text' : 'password';
      button.setAttribute('aria-pressed', String(visible));
      button.setAttribute('aria-label', visible ? '隐藏密码' : '显示密码');
      button.querySelector('use').setAttribute('href', visible ? '#i-eye-off' : '#i-eye');
    });
  });

  const help = document.querySelector('.help-dialog');
  document.querySelector('[data-open-help]')?.addEventListener('click', () => help.showModal());
  document.querySelector('[data-close-help]')?.addEventListener('click', () => help.close());
  help?.addEventListener('click', event => { if (event.target === help) help.close(); });

  const menu = document.querySelector('[data-menu-toggle]');
  const sidebar = document.getElementById('sidebar');
  menu?.addEventListener('click', () => {
    const open = sidebar.classList.toggle('is-open');
    menu.setAttribute('aria-expanded', String(open));
    menu.setAttribute('aria-label', open ? '关闭导航' : '打开导航');
  });
  document.addEventListener('click', event => {
    if (sidebar && menu && !sidebar.contains(event.target) && !menu.contains(event.target)) {
      sidebar.classList.remove('is-open');
      menu.setAttribute('aria-expanded', 'false');
    }
  });

  const form = document.querySelector('[data-login-form]');
  form?.addEventListener('submit', async event => {
    event.preventDefault();
    if (form.classList.contains('is-submitting')) return;
    const button = form.querySelector('[type="submit"]');
    const label = form.querySelector('[data-submit-label]');
    const error = document.getElementById('login-error');
    error.hidden = true;
    form.querySelectorAll('[aria-invalid]').forEach(input => input.removeAttribute('aria-invalid'));
    form.classList.add('is-submitting');
    button.disabled = true;
    label.textContent = '正在验证';
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(form.action, {
        method: 'POST', body: new FormData(form), credentials: 'same-origin',
        headers: { 'Accept': 'application/json' }, signal: controller.signal,
      });
      const contentType = response.headers.get('content-type') || '';
      if (!contentType.includes('application/json')) {
        throw new Error(response.status === 403 ? '页面已过期，请刷新后重新登录。' : '登录服务暂时不可用，请稍后再试。');
      }
      const data = await response.json();
      if (!response.ok) {
        form.querySelector('#password').setAttribute('aria-invalid', 'true');
        throw new Error(data.error || '暂时无法登录，请稍后再试。');
      }
      // Navigation renders the ready workspace with a welcome layer already on top.
      label.textContent = '验证成功';
      window.location.assign(data.redirect);
    } catch (reason) {
      error.textContent = reason.name === 'AbortError' ? '连接超时，请检查网络后重试。' : (reason instanceof TypeError ? '连接失败，请检查网络后重试。' : reason.message);
      error.hidden = false;
      error.setAttribute('tabindex', '-1');
      error.focus();
      form.classList.remove('is-submitting');
      button.disabled = false;
      label.textContent = '登录工作台';
    } finally {
      clearTimeout(timeout);
    }
  });

  const intro = document.querySelector('[data-welcome-intro]');
  if (!intro) return;
  const shell = document.querySelector('[data-workspace-shell]');
  const fill = intro.querySelector('[data-welcome-fill]');
  const number = intro.querySelector('[data-welcome-percent]');
  const grid = intro.querySelector('[data-transition-grid]');
  let done = false;
  let frame = 0;
  const timers = new Set();
  shell.inert = true;

  function finish() {
    if (done) return;
    done = true;
    cancelAnimationFrame(frame);
    timers.forEach(clearTimeout);
    intro.remove();
    shell.inert = false;
    document.body.classList.remove('has-intro');
    document.getElementById('workspace-main')?.focus({ preventScroll: true });
    document.removeEventListener('keydown', onKey);
    document.removeEventListener('visibilitychange', onVisibility);
    window.dispatchEvent(new CustomEvent('labshare:welcome-complete'));
  }

  function later(callback, delay) {
    const timer = setTimeout(() => { timers.delete(timer); if (!done) callback(); }, delay);
    timers.add(timer);
  }
  function onKey(event) {
    if (event.key === 'Escape') finish();
    if (event.key === 'Tab') {
      event.preventDefault();
      intro.querySelector('[data-skip-intro]').focus();
    }
  }
  function onVisibility() { if (document.hidden) finish(); }
  intro.querySelector('[data-skip-intro]').addEventListener('click', finish);
  document.addEventListener('keydown', onKey);
  document.addEventListener('visibilitychange', onVisibility);
  // A stalled animation must never trap an authenticated user.
  later(finish, 7000);

  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    finish();
    return;
  }
  intro.querySelector('[data-skip-intro]').focus({ preventScroll: true });

  function revealWorkspace() {
    const columns = Math.max(5, Math.min(20, Math.ceil(window.innerWidth / 105)));
    const rows = Math.ceil(window.innerHeight / (window.innerWidth / columns));
    grid.style.gridTemplateColumns = `repeat(${columns}, 1fr)`;
    grid.style.gridTemplateRows = `repeat(${rows}, 1fr)`;
    const cells = document.createDocumentFragment();
    let maxCover = 0;
    let maxReveal = 0;
    for (let row = 0; row < rows; row++) {
      for (let column = 0; column < columns; column++) {
        const cell = document.createElement('span');
        cell.className = 'transition-tile';
        const ripple = ((row * 17 + column * 13) % 7) * 26;
        const coverDelay = ((columns - 1 - column) + (rows - 1 - row)) * 18 + ripple;
        const revealDelay = (column + row) * 15 + ripple;
        cell.style.setProperty('--cover-delay', `${coverDelay}ms`);
        cell.style.setProperty('--reveal-delay', `${revealDelay}ms`);
        maxCover = Math.max(maxCover, coverDelay);
        maxReveal = Math.max(maxReveal, revealDelay);
        cells.appendChild(cell);
      }
    }
    grid.appendChild(cells);
    // Commit the initial scale before changing the transition state.
    grid.getBoundingClientRect();
    intro.classList.add('is-covering');
    later(() => {
      intro.classList.add('is-covered');
      frame = requestAnimationFrame(() => {
        if (done) return;
        intro.classList.add('is-revealing');
        later(finish, maxReveal + 460);
      });
    }, maxCover + 270);
  }

  async function start() {
    // The percent is the welcome transition's progress; authentication is complete.
    await Promise.race([document.fonts.ready, new Promise(resolve => later(resolve, 1000))]);
    if (done) return;
    let began;
    const duration = 1800;
    function tick(now) {
      if (done) return;
      began ??= now;
      const elapsed = Math.min(1, (now - began) / duration);
      const progress = elapsed < 1 ? Math.min(99, Math.floor((1 - Math.pow(1 - elapsed, 1.35)) * 100)) : 100;
      number.textContent = String(progress);
      fill.style.clipPath = `inset(${100 - progress}% 0 0 0)`;
      if (elapsed < 1) frame = requestAnimationFrame(tick);
      else later(revealWorkspace, 170);
    }
    frame = requestAnimationFrame(tick);
  }
  start().catch(finish);
})();
