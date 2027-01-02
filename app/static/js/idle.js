(function () {
  var body = document.body;
  if (!body || body.getAttribute("data-idle-logout") !== "1") {
    return;
  }

  var idleSeconds = parseInt(body.getAttribute("data-idle-seconds") || "3600", 10);
  if (!idleSeconds || idleSeconds < 1) {
    idleSeconds = 3600;
  }
  var loginPath = body.getAttribute("data-idle-login") || "/login";
  var nextPath = body.getAttribute("data-idle-next") || "";
  var idleMs = idleSeconds * 1000;
  var pingEveryMs = 4 * 60 * 1000;
  var lastActive = new Date().getTime();
  var lastPing = lastActive;
  var timer = null;
  var signedOut = false;

  function nowMs() {
    return new Date().getTime();
  }

  function loginUrl() {
    var url = loginPath + "?reason=idle";
    if (nextPath && nextPath.charAt(0) === "/" && nextPath.charAt(1) !== "/") {
      url += "&next=" + encodeURIComponent(nextPath);
    }
    return url;
  }

  function signOut() {
    if (signedOut) {
      return;
    }
    signedOut = true;
    window.location.replace(loginUrl());
  }

  function ping() {
    var stamp = nowMs();
    if (stamp - lastPing < pingEveryMs) {
      return;
    }
    lastPing = stamp;
    try {
      var xhr = new XMLHttpRequest();
      xhr.open("GET", "/session/ping", true);
      xhr.onreadystatechange = function () {
        if (xhr.readyState !== 4) {
          return;
        }
        if (xhr.status === 401 || xhr.status === 403) {
          signOut();
        }
      };
      xhr.send(null);
    } catch (err) {
      lastPing = 0;
    }
  }

  function schedule() {
    if (timer) {
      clearTimeout(timer);
    }
    var wait = idleMs - (nowMs() - lastActive);
    if (wait < 250) {
      wait = 250;
    }
    timer = setTimeout(function () {
      if (nowMs() - lastActive >= idleMs) {
        signOut();
      } else {
        schedule();
      }
    }, wait);
  }

  function markActive() {
    if (signedOut) {
      return;
    }
    lastActive = nowMs();
    ping();
    schedule();
  }

  var events = ["click", "keydown", "mousedown", "touchstart", "scroll", "mousemove"];
  for (var i = 0; i < events.length; i += 1) {
    if (document.addEventListener) {
      document.addEventListener(events[i], markActive, false);
    } else if (document.attachEvent) {
      document.attachEvent("on" + events[i], markActive);
    }
  }

  schedule();
})();
