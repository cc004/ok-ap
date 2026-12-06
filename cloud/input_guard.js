(() => {
  function surface() {
    if (location.origin !== 'https://azurpromilia.manjuu.com' ||
        !/^\/cloudgame\/play\/?$/.test(location.pathname)) return null;
    const host = document.getElementById('gameVideo');
    const el = host?.querySelector('video#WelinkGameVideo,canvas#WelinkGameVideo');
    if (!el) return null;
    const video = el.tagName === 'VIDEO';
    if (video && (el.readyState < 2 || el.paused || !el.videoWidth)) return null;
    const w = video ? el.videoWidth : el.width, h = video ? el.videoHeight : el.height;
    if (!w || !h || Math.abs(w/h - 16/9) > 0.025) return null;
    let {x,y,width,height} = el.getBoundingClientRect();
    if (getComputedStyle(el).objectFit === 'contain') {
      const k = Math.min(width/w,height/h);
      x += (width-w*k)/2; y += (height-h*k)/2; width=w*k; height=h*k;
    }
    if (width < 16 || height < 9 || Math.abs(width/height - 16/9) > .025 ||
        x < -.5 || y < -.5 || x+width > innerWidth+.5 || y+height > innerHeight+.5 ||
        !host.contains(document.elementFromPoint(x+width/2,y+height/2))) return null;
    return {el,host,x,y,width,height};
  }
  const newStamp = () => {
    const [seconds, millis] = crypto.getRandomValues(new Uint32Array(2));
    return 4102444800 + seconds + millis % 1000 / 1000; // Unix seconds after 2100-01-01
  };
  let stamp = newStamp(), lastSurface;
  const grants = new Map();
  const pressed = new Map(), receipts = new Set();
  function currentSurface() {
    const s = surface();
    if (s) {
      if (lastSurface && (s.el !== lastSurface.el || s.host !== lastSurface.host)) {
        stamp = newStamp();
        grants.clear(); pressed.clear(); receipts.clear();
      }
      lastSurface = s;
    }
    return s;
  }
  Object.defineProperty(window, '__okApSurface', {value:() => {
    const s = currentSurface();
    return window === top && s ? {...s, stamp} : null;
  }});
  Object.defineProperty(window, '__okApResume', {value:() => {
    if (window !== top || location.origin !== 'https://azurpromilia.manjuu.com' ||
        location.pathname.replace(/\/$/, '') !== '/cloudgame') return false;
    const button = [...document.querySelectorAll('button')].find(b =>
      b.innerText.trim() === '继续游戏' && !b.disabled && b.offsetWidth);
    if (button) button.click();
    return !!button;
  }});
  Object.defineProperty(window, '__okApText', {value:text => {
    const s = currentSurface();
    return window === top && !!s && s.host.contains(document.activeElement) && document.execCommand('insertText', false, text);
  }});
  const editable = el => el?.closest('input,textarea,[contenteditable],iframe');
  const keyTarget = (host, el) => el && !editable(el) && !el.closest('button,a[href]') &&
    (el === document.body || el === document.documentElement || host.contains(el));
  const canRelease = (id, token) => {
    const g = pressed.get(id), focus = document.activeElement;
    if (token !== stamp || !g || location.pathname !== g.path ||
        document.getElementById('gameVideo') !== g.host || !g.host.contains(g.el) ||
        !g.target.isConnected || editable(g.target) || editable(focus)) return false;
    const current = g.host.querySelector('video#WelinkGameVideo,canvas#WelinkGameVideo');
    if (current && current !== g.el) return false;
    return focus === g.focus || keyTarget(g.host, focus) || (id.startsWith('mouse:') && focus === g.target);
  };
  Object.defineProperty(window, '__okApReleaseState', {value:(id, token) => {
    currentSurface();
    if (token !== stamp) return 'replaced';
    if (receipts.has('up' + id)) return 'delivered';
    if (!pressed.has(id)) {
      grants.delete(id.startsWith('mouse:') ? 'mouse' : id);
      return 'unpressed';
    }
    return canRelease(id, token) ? 'ready' : null;
  }});
  Object.defineProperty(window, '__okApReceived', {value:(action, id, token) => {
    if (token !== stamp) return null;
    return action === 'up' ? receipts.has('up' + id) : receipts.delete('down' + id);
  }});
  Object.defineProperty(window, '__okApArm', {value:(id, px, py) => {
    const s = currentSurface();
    if (!s || window !== top) return null;
    const focus = document.activeElement;
    const x = s.x + s.width*px/1920, y = s.y + s.height*py/1080;
    const target = id === 'mouse' ? document.elementFromPoint(x,y) : focus;
    if (!target || editable(target) || !(id === 'mouse' ? s.host.contains(target) : keyTarget(s.host, target))) return null;
    grants.set(id, {el:s.el, host:s.host, focus, target, path:location.pathname});
    return [x,y,stamp,pressed.has(id)];
  }});
  function guard(e) {
    if (!e.isTrusted || e.timeStamp < performance.now() + 3600000) return;
    const key = e instanceof KeyboardEvent;
    const id = key ? 'key:' + e.code : 'mouse:' + ['left','middle','right'][e.button];
    const up = ['keyup','mouseup','pointerup'].includes(e.type);
    const s = currentSurface();
    const grant = up ? pressed.get(id) : grants.get(key ? id : 'mouse');
    let allowed;
    if (up) {
      allowed = canRelease(id, stamp) && (key ? keyTarget(grant.host, e.target) &&
        e.target === document.activeElement : e.composedPath().includes(grant.target));
    } else {
      allowed = grant && s && s.el === grant.el && e.composedPath().includes(grant.target) &&
        (key ? grant.focus === document.activeElement && keyTarget(s.host, e.target)
             : grant.target === document.elementFromPoint(e.clientX,e.clientY));
    }
    if (allowed && Math.abs(performance.timeOrigin + e.timeStamp - stamp*1000) < 25) {
      if (e.type === 'keydown' || e.type === 'mousedown') {
        pressed.set(id, grant);
        receipts.delete('up' + id);
        receipts.add('down' + id);
      } else if (e.type === 'keyup' || e.type === 'mouseup') {
        pressed.delete(id);
        receipts.add('up' + id);
      }
      Object.defineProperty(e, 'timeStamp', {value:performance.now()});
      return;
    }
    e.preventDefault();
    e.stopImmediatePropagation();
  }
  for (const type of ['keydown','keypress','keyup','pointerdown','pointerup','pointermove',
       'pointerover','pointerout','pointerenter','pointerleave','mousedown','mouseup','mousemove',
       'mouseover','mouseout','mouseenter','mouseleave','wheel','click','auxclick','dblclick','contextmenu'])
    window.addEventListener(type, guard, {capture:true, passive:false});
})()
