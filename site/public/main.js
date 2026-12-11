// Fills the download buttons with the latest release from GitHub.
// Without JavaScript, or if the API call fails, the buttons keep pointing at the latest release page.
(function () {
  "use strict";

  var REPO = "ftama0/odoodeck";
  var API = "https://api.github.com/repos/" + REPO + "/releases/latest";
  var DOWNLOAD_PREFIX = "https://github.com/" + REPO + "/releases/download/";
  var CACHE_KEY = "odoodeck-latest-release";
  var CACHE_MS = 10 * 60 * 1000;

  function formatSize(bytes) {
    return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  }

  function formatDate(iso) {
    var d = new Date(iso);
    if (isNaN(d)) return "";
    return d.toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });
  }

  function pick(assets, test) {
    for (var i = 0; i < assets.length; i++) {
      var a = assets[i];
      if (test.test(a.name) && a.browser_download_url.indexOf(DOWNLOAD_PREFIX) === 0) return a;
    }
    return null;
  }

  function setText(selector, text) {
    document.querySelectorAll(selector).forEach(function (el) {
      el.textContent = text;
    });
  }

  function apply(release) {
    var assets = release.assets || [];
    var exe = pick(assets, /_x64-setup\.exe$/i);
    var msi = pick(assets, /\.msi$/i);
    var version = String(release.tag_name || "").replace(/^v/, "");
    var date = formatDate(release.published_at);

    if (exe) {
      document.querySelectorAll('[data-dl="exe"], [data-dl="primary-hero"]').forEach(function (el) {
        el.href = exe.browser_download_url;
      });
      setText('[data-size="exe"]', exe.name + " · " + formatSize(exe.size) + " · recommended");
    }
    if (msi) {
      document.querySelectorAll('[data-dl="msi"]').forEach(function (el) {
        el.href = msi.browser_download_url;
      });
      setText('[data-size="msi"]', msi.name + " · " + formatSize(msi.size));
    }

    var info = document.querySelector("[data-release-info]");
    if (info && version) {
      info.textContent = "";
      info.append("Version ");
      var strong = document.createElement("strong");
      strong.textContent = version;
      info.append(strong);
      if (date) info.append(" · released " + date);
    }

    var line = document.querySelector("[data-release-line]");
    if (line && version) {
      line.textContent = "Latest: " + version + (date ? " (" + date + ")" : "") +
        " · Windows 10 and 11, 64-bit · no administrator rights";
    }

    var status = document.querySelector("[data-release-status]");
    if (status && release.html_url && release.html_url.indexOf("https://github.com/" + REPO + "/") === 0) {
      status.textContent = "";
      var notes = document.createElement("a");
      notes.href = release.html_url;
      notes.rel = "noopener";
      notes.textContent = "Release notes for " + (version || "this release");
      var all = document.createElement("a");
      all.href = "https://github.com/" + REPO + "/releases";
      all.rel = "noopener";
      all.textContent = "all releases";
      status.append(notes, " · ", all, " on GitHub.");
    }
  }

  function fromCache() {
    try {
      var raw = sessionStorage.getItem(CACHE_KEY);
      if (!raw) return null;
      var item = JSON.parse(raw);
      return Date.now() - item.at < CACHE_MS ? item.release : null;
    } catch (e) {
      return null;
    }
  }

  function toCache(release) {
    try {
      sessionStorage.setItem(CACHE_KEY, JSON.stringify({ at: Date.now(), release: release }));
    } catch (e) {
      /* storage may be unavailable: ignore */
    }
  }

  function slim(r) {
    return {
      tag_name: r.tag_name,
      published_at: r.published_at,
      html_url: r.html_url,
      assets: (r.assets || []).map(function (a) {
        return { name: a.name, size: a.size, browser_download_url: a.browser_download_url };
      }),
    };
  }

  var cached = fromCache();
  if (cached) {
    apply(cached);
    return;
  }

  if (!window.fetch) return;
  fetch(API, { headers: { Accept: "application/vnd.github+json" } })
    .then(function (res) {
      if (!res.ok) throw new Error("GitHub API " + res.status);
      return res.json();
    })
    .then(function (data) {
      var release = slim(data);
      toCache(release);
      apply(release);
    })
    .catch(function () {
      var status = document.querySelector("[data-release-status]");
      if (status) {
        status.textContent = "";
        status.append("Could not load the latest version just now. The buttons open the ");
        var a = document.createElement("a");
        a.href = "https://github.com/" + REPO + "/releases/latest";
        a.rel = "noopener";
        a.textContent = "latest release page";
        status.append(a, " on GitHub instead.");
      }
    });
})();
