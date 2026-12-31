(function () {
  var root = document.documentElement;
  if (root.className.indexOf("js") === -1) {
    root.className += (root.className ? " " : "") + "js";
  }

  var STATUSES = ["unclaimed", "claimed", "submitted", "in_progress", "void"];
  var live = document.getElementById("status-live");

  function announce(text) {
    if (live) {
      live.textContent = text;
    }
  }

  function setStatusClass(select, status) {
    var i;
    for (i = 0; i < STATUSES.length; i += 1) {
      select.classList.remove("status-" + STATUSES[i]);
    }
    select.classList.add("status-" + (status || "unclaimed"));
    select.setAttribute("data-status", status || "unclaimed");
  }

  function messageEl(form) {
    return form.querySelector(".status-save-msg");
  }

  function showMessage(form, text, isError) {
    var el = messageEl(form);
    if (!el) {
      return;
    }
    el.textContent = text || "";
    if (isError) {
      el.className = "status-save-msg is-error";
    } else {
      el.className = "status-save-msg";
    }
  }

  function postStatus(form, select, previous) {
    var next = select.value;
    setStatusClass(select, next);
    showMessage(form, "", false);
    announce("Saving status");

    var body = new FormData(form);
    var headers = { Accept: "application/json" };

    function fail(text) {
      select.value = previous;
      setStatusClass(select, previous);
      showMessage(form, text || "Could not save status.", true);
      announce(text || "Could not save status.");
    }

    function done(ok, payload) {
      if (!ok) {
        fail((payload && (payload.detail || payload.message)) || "Could not save status.");
        return;
      }
      var saved = (payload && payload.status) || next;
      select.value = saved;
      setStatusClass(select, saved);
      showMessage(form, "Saved", false);
      announce("Saved");
      window.setTimeout(function () {
        var el = messageEl(form);
        if (el && el.textContent === "Saved") {
          showMessage(form, "", false);
        }
      }, 1600);
    }

    if (window.fetch) {
      window
        .fetch(form.action, {
          method: "POST",
          body: body,
          credentials: "same-origin",
          headers: headers,
        })
        .then(function (response) {
          return response.json().then(
            function (payload) {
              done(response.ok && payload && payload.ok !== false, payload);
            },
            function () {
              fail("Could not save status.");
            }
          );
        })
        .catch(function () {
          fail("Could not save status.");
        });
      return;
    }

    var xhr = new XMLHttpRequest();
    xhr.open("POST", form.action, true);
    xhr.setRequestHeader("Accept", "application/json");
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) {
        return;
      }
      var payload = null;
      try {
        payload = JSON.parse(xhr.responseText || "{}");
      } catch (err) {
        payload = null;
      }
      done(xhr.status >= 200 && xhr.status < 300 && payload && payload.ok !== false, payload);
    };
    xhr.send(body);
  }

  var forms = document.querySelectorAll("form.status-edit");
  var i;
  for (i = 0; i < forms.length; i += 1) {
    (function (form) {
      var select = form.querySelector("select.status-select");
      if (!select) {
        return;
      }
      select.addEventListener("change", function () {
        var previous = select.getAttribute("data-status") || "unclaimed";
        postStatus(form, select, previous);
      });
    })(forms[i]);
  }
})();
