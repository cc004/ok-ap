(request) => {
  if (window !== top || location.origin !== 'https://azurpromilia.manjuu.com') return 'outside';
  const path = location.pathname.replace(/\/$/, '');
  if (path !== '/cloudgame' && path !== '/cloudgame/play') return 'outside';
  const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible';
  // Read visible site controls and error overlays. Game pixels live in a canvas or video.
  const nodes = [...document.querySelectorAll('button,[role=button],a,span,p,div,h1,h2,h3,label')].filter(
    el => el.childElementCount < 2 && !el.closest('[contenteditable=true]') && visible(el) && !el.disabled);
  const texts = nodes.map(el => (el.innerText || '').trim());
  const control = name => nodes[texts.indexOf(name)];
  const loginForm = [...document.querySelectorAll('input[type=password],input[type=tel],input[autocomplete=one-time-code]')]
    .some(el => !el.closest('#gameVideo') && visible(el)) ||
    ['获取验证码','验证码登录','扫码登录','账号登录'].some(control);
  const queued = texts.some(t => t.length < 120 && /正在排队|排队中|退出排队|前方.{0,12}\d+\s*人/.test(t));
  const failed = texts.some(t => t.length < 160 && /初始化失败|网络重连失败|串流连接失败|游戏启动失败/.test(t));
  let phase = path === '/cloudgame/play' ? 'play' : 'lobby';
  if (loginForm) phase = 'login';
  else if (queued) phase = 'queue';
  else if (failed) phase = 'error';
  else if (phase === 'lobby') {
    if (control('继续游戏')) phase = 'resume';
    else if (control('开始游戏')) phase = 'start';
    else if (['登录','立即登录','登录/注册'].some(control)) phase = 'login';
  }
  // Recheck the phase in the very same document evaluation that would act on it.
  if (phase === request.phase) {
    if (request.action === 'reload' && phase !== 'login' && phase !== 'queue') {
      location.reload();
      return 'reloading';
    }
    if (request.action === 'enter' && (phase === 'resume' || phase === 'start')) {
      control(phase === 'resume' ? '继续游戏' : '开始游戏').click();
      return 'entering';
    }
  }
  return phase;
}
