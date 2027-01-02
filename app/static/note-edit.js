(function () {
  var root = document.documentElement;
  if (root.className.indexOf("js") === -1) {
    root.className += (root.className ? " " : "") + "js";
  }

  var live = document.getElementById("note-live");

  function announce(text) {
    if (live) {
      live.textContent = text;
    }
  }

  function messageEl(form) {
    return form.querySelector(".note-save-msg");
  }

  function showMessage(form, text, isError) {
    var el = messageEl(form);
    if (!el) {
      return;
    }
    el.textContent = text || "";
    if (isError) {
      el.className = "note-save-msg is-error";
    } else {
      el.className = "note-save-msg";
    }
  }

  function metaEl(form) {
    return form.querySelector(".note-meta");
  }

  function applySaved(form, payload) {
    var area = form.querySelector("textarea");
    if (area && payload && typeof payload.note === "string") {
      area.value = payload.note;
    }
    var meta = metaEl(form);
    if (meta && payload) {
      var who = payload.updated_by || "";
      var when = payload.updated_label || "";
      if (who || when) {
        meta.textContent = "Last updated by " + (who || "admin") + (when ? " at " + when : "");
      }
    }
  }

  function postNote(form) {
    showMessage(form, "", false);
    announce("Saving note");
    var body = new FormData(form);
    var headers = { Accept: "application/json" };

    function fail(text) {
      showMessage(form, text || "Could not save note.", true);
      announce(text || "Could not save note.");
    }

    function done(ok, payload) {
      if (!ok) {
        fail((payload && (payload.detail || payload.message)) || "Could not save note.");
        return;
      }
      applySaved(form, payload || {});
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
              fail("Could not save note.");
            }
          );
        })
        .catch(function () {
          fail("Could not save note.");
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

  var forms = document.querySelectorAll("form.note-edit");
  var i;
  for (i = 0; i < forms.length; i += 1) {
    (function (form) {
      form.addEventListener("submit", function (event) {
        if (event && event.preventDefault) {
          event.preventDefault();
        }
        postNote(form);
      });
    })(forms[i]);
  }
})();
