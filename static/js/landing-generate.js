(function () {
  "use strict";

  var STORAGE_KEY = "liturgyflow.landing.generate.v1";

  var PRESET_THEMES = [
    {
      id: "theme1",
      name: "Theme 1 · Liturgy Flow",
      note: "Black background with amber titles.",
      bg: "#000000",
      primary: "#f0fdf4",
      accent: "#ffb800",
      text: "#f0fdf4",
      font: "Arial, Helvetica, sans-serif",
    },
    {
      id: "theme2",
      name: "Theme 2 · Midnight",
      note: "Black background, all text white.",
      bg: "#000000",
      primary: "#ffffff",
      accent: "#ffffff",
      text: "#ffffff",
      font: "Arial, Helvetica, sans-serif",
    },
    {
      id: "theme3",
      name: "Theme 3 · Paper",
      note: "White background, all text black.",
      bg: "#ffffff",
      primary: "#000000",
      accent: "#000000",
      text: "#000000",
      font: "Arial, Helvetica, sans-serif",
    },
  ];

  var MOOD_PICK_SECTIONS = [
    { key: "entrance", label: "Entrance", slotKey: "entrance", count: 1 },
    { key: "offertory", label: "Offertory", slotKey: "offertory", count: 1 },
    { key: "communion", label: "Communion", slotKeys: ["communion_1", "communion_2"], count: 2 },
    { key: "recessional", label: "Recessional", slotKey: "recessional", count: 1 },
  ];

  var GOSPEL_MOOD_RELATED = {
    triumphant: ["reverent"],
    solemn: ["reverent", "mercy", "waiting"],
    waiting: ["solemn", "journey", "reverent"],
    mercy: ["solemn", "reverent"],
    journey: ["reverent", "mercy", "waiting"],
    reverent: ["solemn", "journey", "waiting"],
  };

  var state = {
    step: 1,
    language: "english",
    themeId: "theme1",
    celebrant: "",
    massDate: "",
    preview: null,
    songs: [],
    includeLeaflet: false,
    generating: false,
  };

  function $(id) {
    return document.getElementById(id);
  }

  function formatDateInput(date) {
    var d = date instanceof Date ? date : new Date(date);
    if (Number.isNaN(d.getTime())) return "";
    return (
      d.getFullYear() +
      "-" +
      String(d.getMonth() + 1).padStart(2, "0") +
      "-" +
      String(d.getDate()).padStart(2, "0")
    );
  }

  function upcomingSundayISO(base) {
    var d = base ? new Date(base.getFullYear(), base.getMonth(), base.getDate()) : new Date();
    if (!(d instanceof Date) || Number.isNaN(d.getTime())) {
      d = new Date();
      d = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    }
    var dow = d.getDay();
    var add = dow === 0 ? 0 : 7 - dow;
    d.setDate(d.getDate() + add);
    return formatDateInput(d);
  }

  function formatNiceDate(iso) {
    var parts = String(iso || "").split("-");
    if (parts.length !== 3) return iso || "";
    var d = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function getSupabaseToken() {
    try {
      for (var i = 0; i < localStorage.length; i++) {
        var k = localStorage.key(i);
        if (!k || k.indexOf("sb-") !== 0 || k.indexOf("-auth-token") !== k.length - 11) continue;
        var raw = localStorage.getItem(k);
        if (!raw || raw === "null") continue;
        var parsed = JSON.parse(raw);
        if (parsed && parsed.access_token) return parsed.access_token;
      }
    } catch (_e) { /* ignore */ }
    return null;
  }

  function authHeaders() {
    var headers = { "Content-Type": "application/json" };
    var token = getSupabaseToken();
    if (token) headers.Authorization = "Bearer " + token;
    return headers;
  }

  async function postJSON(url, body) {
    var res = await fetch(url, {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(body),
    });
    var data = await res.json().catch(function () { return {}; });
    if (!res.ok) {
      var detail = data.detail || data.error || res.statusText;
      var message = detail;
      if (detail && typeof detail === "object") {
        message = detail.message || JSON.stringify(detail);
      }
      var err = new Error(typeof message === "string" ? message : JSON.stringify(message));
      err.status = res.status;
      err.detail = detail;
      throw err;
    }
    return data;
  }

  function landingAutoConfig(language) {
    var lang = String(language || "english").toLowerCase();
    var isTagalog = lang === "tagalog";
    var isCebuano = lang === "cebuano" || lang === "bisaya" || lang === "visaya";
    var vernacular = isTagalog ? "tagalog" : (isCebuano ? "cebuano" : "english");
    return {
      mass_language: vernacular,
      our_father_choice: isTagalog ? "tagalog" : (isCebuano ? "visaya" : "english"),
      creed_choice: (isTagalog || isCebuano) ? "apostles" : "nicene",
      kyrie_choice: isTagalog ? "tagalog" : (isCebuano ? "cebuano" : "english"),
      songLanguageFilter: isTagalog ? "Tagalog" : (isCebuano ? "Cebuano" : "English"),
      hymn_lyrics_layout: "dual",
      poster_template: "liturgical_color",
      include_gospel_art: false,
      include_ai_mass_poster: false,
      include_social_exports: false,
      include_church_logo: false,
      include_church_name: false,
      lotw_poster: "lotw3",
      lote_poster: "lote3",
      divider_style: "divider3",
    };
  }

  function inferGospelMoodKey(preview) {
    if (!preview || preview.ok === false) return "reverent";
    var seasonKey = String(preview.season || "").toLowerCase().replace(/\s+/g, "_");
    var blob = [
      preview.title,
      preview.gospel_reference,
      (preview.gospel_text || "").slice(0, 600),
      (preview.gospel_quote || "").slice(0, 400),
      seasonKey.replace(/_/g, " "),
    ]
      .join(" ")
      .toLowerCase();

    if (
      /\b(resurrection|risen|empty tomb|easter|alleluia|ascension|pentecost)\b/.test(blob) ||
      ["easter", "pentecost"].indexOf(seasonKey) >= 0
    ) {
      return "triumphant";
    }
    if (
      seasonKey === "advent" ||
      /\b(emmanuel|prepare the way|stay awake|keep watch|coming of the son|maranatha|wait for the lord)\b/.test(blob)
    ) {
      return "waiting";
    }
    if (
      seasonKey === "lent" ||
      /\b(repent|fast|desert|temptation|passion|cross|suffer|ashes)\b/.test(blob)
    ) {
      return "solemn";
    }
    if (/\b(heal|blind|lame|paralytic|mercy|forgiv|compassion|bless|comfort|weep|touch)\b/.test(blob)) {
      return "mercy";
    }
    if (
      /\b(disciples|apostles|journey|road|follow|sent |mission|boat|sea|walk|teach)\b/.test(blob)
    ) {
      return "journey";
    }
    return "reverent";
  }

  function normSongLangToken(s) {
    return String(s || "").trim().toLowerCase();
  }

  function songMatchesLangFilter(song, filter) {
    var f = normSongLangToken(filter) || "english";
    var lang = normSongLangToken(song.language || "");
    if (f === "tagalog") {
      return lang === "tagalog" || lang.indexOf("tagalog") >= 0 || lang === "filipino";
    }
    if (f === "cebuano" || f === "visaya" || f === "bisaya") {
      return (
        lang === "cebuano" ||
        lang === "visaya" ||
        lang === "bisaya" ||
        lang.indexOf("cebuano") >= 0 ||
        lang.indexOf("visaya") >= 0 ||
        lang.indexOf("bisaya") >= 0
      );
    }
    return lang === "english" || lang.indexOf("english") >= 0 || !lang;
  }

  function songGospelMoods(row) {
    if (Array.isArray(row.gospel_moods) && row.gospel_moods.length) return row.gospel_moods;
    return [];
  }

  function moodMatchScore(moods, moodKey) {
    if (!moods || !moods.length) return 1;
    if (moodKey === "waiting") {
      if (moods.indexOf("solemn") >= 0 || moods.indexOf("journey") >= 0 || moods.indexOf("waiting") >= 0) return 3;
      if (moods.indexOf("reverent") >= 0 || moods.indexOf("mercy") >= 0) return 2;
      return 1;
    }
    if (moods.indexOf(moodKey) >= 0) return 3;
    var related = GOSPEL_MOOD_RELATED[moodKey] || [];
    for (var i = 0; i < related.length; i++) {
      if (moods.indexOf(related[i]) >= 0) return 2;
    }
    return 1;
  }

  function seasonTagBoost(row, seasonKey) {
    var tags = Array.isArray(row && row.seasons) ? row.seasons : ["all"];
    var sk = String(seasonKey || "").toLowerCase().replace(/\s+/g, "_");
    for (var i = 0; i < tags.length; i++) {
      if (String(tags[i] || "").toLowerCase().replace(/\s+/g, "_") === sk) return 40;
    }
    for (var j = 0; j < tags.length; j++) {
      if (String(tags[j] || "").toLowerCase() === "all") return 12;
    }
    return 0;
  }

  function shuffleArray(arr) {
    for (var i = arr.length - 1; i > 0; i--) {
      var j = Math.floor(Math.random() * (i + 1));
      var tmp = arr[i];
      arr[i] = arr[j];
      arr[j] = tmp;
    }
    return arr;
  }

  function normSongTitle(title) {
    return String(title || "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, " ")
      .replace(/^\s+|\s+$/g, "");
  }

  function markSongUsed(exclude, row) {
    var id = String((row && row.id) || "").trim().toLowerCase();
    var title = normSongTitle(row && row.title);
    if (id) exclude.add("id:" + id);
    if (title) exclude.add("title:" + title);
  }

  function songIsUsed(exclude, row) {
    var id = String((row && row.id) || "").trim().toLowerCase();
    var title = normSongTitle(row && (row.title || row.id));
    if (id && exclude.has("id:" + id)) return true;
    if (title && exclude.has("title:" + title)) return true;
    return false;
  }

  function catalogSectionRows(catalog, section) {
    return (catalog && catalog[section]) || [];
  }

  function allCatalogRows(catalog) {
    var out = [];
    var seen = new Set();
    Object.keys(catalog || {}).forEach(function (sec) {
      // Never pull Meditation catalog songs into Mass auto-suggestions.
      if (String(sec || "").toLowerCase() === "meditation") return;
      catalogSectionRows(catalog, sec).forEach(function (row) {
        var id = String((row && row.id) || "");
        var key = id || normSongTitle(row && row.title) + "@" + sec;
        if (!key || seen.has(key)) return;
        seen.add(key);
        out.push(row);
      });
    });
    return out;
  }

  function pickMoodSongsForSection(catalog, section, moodKey, count, excludeIds, langFilter, seasonKey) {
    var sec = String(section || "").trim().toLowerCase();
    if (sec === "meditation") return [];
    var exclude = excludeIds || new Set();
    var wanted = Math.max(1, count || 1);
    var primary = catalogSectionRows(catalog, section);
    var extra = allCatalogRows(catalog).filter(function (row) {
      return primary.indexOf(row) < 0;
    });
    var rows = primary.concat(extra);
    if (!rows.length) return [];
    var sk = String(seasonKey || "").toLowerCase().replace(/\s+/g, "_") || "ordinary_time";

    var scored = rows
      .map(function (row) {
        var moods = songGospelMoods(row);
        var match = moodMatchScore(moods, moodKey);
        var lyrics = row.has_lyrics ? 1 : 0;
        var lang = songMatchesLangFilter(row, langFilter) ? 1 : 0;
        var sameSection = primary.indexOf(row) >= 0 ? 1 : 0;
        var season = seasonTagBoost(row, sk);
        var titleBlob = String((row && row.title) || "").toLowerCase();
        var adventBoost = 0;
        if (sk === "advent") {
          if (/emmanuel|halina|balang araw|o come o come|maranatha|prepare/.test(titleBlob)) adventBoost = 24;
          if (/risen|easter|silent night|ashes|born today/.test(titleBlob)) adventBoost -= 40;
        }
        var jitter = Math.random() * 0.5;
        return {
          row: row,
          match: match,
          score: sameSection * 40 + season * 3 + adventBoost + match * 100 + lyrics * 10 + lang * 5 + jitter,
        };
      })
      .filter(function (item) {
        return item.row && !songIsUsed(exclude, item.row) && item.score > -30;
      });
    if (!scored.length) return [];
    scored.sort(function (a, b) { return b.score - a.score; });
    var bestMatch = scored[0].match;
    var minMatch = bestMatch >= 2 ? 2 : 1;
    var preferred = scored.filter(function (item) { return item.match >= minMatch; });
    var topMatch = preferred[0].match;
    var tier = preferred.filter(function (item) { return item.match === topMatch; });
    var rest = preferred.filter(function (item) { return item.match !== topMatch; });
    var ordered = shuffleArray(tier.slice()).concat(rest).concat(
      scored.filter(function (item) { return item.match < minMatch; })
    );
    var picked = [];
    ordered.forEach(function (item) {
      if (picked.length >= wanted) return;
      var row = item.row;
      if (!row || songIsUsed(exclude, row)) return;
      picked.push(row);
      markSongUsed(exclude, row);
    });
    return picked;
  }

  function previewCatalog(preview) {
    return (preview && preview.songs_by_section) || {};
  }

  function buildSongSelections(preview, language) {
    var catalog = previewCatalog(preview);
    var cfg = landingAutoConfig(language);
    var moodKey = inferGospelMoodKey(preview);
    var seasonKey = String((preview && preview.season) || "").toLowerCase().replace(/\s+/g, "_") || "ordinary_time";
    var exclude = new Set();
    var selections = [];

    MOOD_PICK_SECTIONS.forEach(function (sec) {
      var songs = pickMoodSongsForSection(
        catalog,
        sec.key,
        moodKey,
        sec.count || 1,
        exclude,
        cfg.songLanguageFilter,
        seasonKey
      );
      if (sec.slotKeys) {
        songs.forEach(function (row, i) {
          if (!row || !sec.slotKeys[i]) return;
          selections.push({
            slotKey: sec.slotKeys[i],
            id: row.id,
            title: row.title || row.id,
            label: sec.label + (sec.count > 1 ? " " + (i + 1) : ""),
          });
        });
        return;
      }
      var row = songs[0];
      if (!row) return;
      selections.push({
        slotKey: sec.slotKey,
        id: row.id,
        title: row.title || row.id,
        label: sec.label,
      });
    });

    if (preview && preview.default_song_selections) {
      var defaults = preview.default_song_selections;
      var haveSlots = {};
      selections.forEach(function (item) { haveSlots[item.slotKey] = true; });
      var fallback = [
        { slotKey: "entrance", label: "Entrance", id: defaults.entrance, section: "entrance" },
        { slotKey: "offertory", label: "Offertory", id: defaults.offertory, section: "offertory" },
        { slotKey: "communion_1", label: "Communion 1", id: defaults.communion_1, section: "communion" },
        { slotKey: "communion_2", label: "Communion 2", id: defaults.communion_2, section: "communion" },
        { slotKey: "recessional", label: "Recessional", id: defaults.recessional, section: "recessional" },
      ];
      fallback.forEach(function (item) {
        if (haveSlots[item.slotKey] || !item.id) return;
        var title = titleFromPreview(catalog, item.section, item.id) || item.id;
        var row = { id: item.id, title: title };
        if (songIsUsed(exclude, row)) return;
        markSongUsed(exclude, row);
        haveSlots[item.slotKey] = true;
        selections.push({
          slotKey: item.slotKey,
          id: item.id,
          title: title,
          label: item.label,
        });
      });
    }
    var slotOrder = ["entrance", "offertory", "communion_1", "communion_2", "recessional"];
    selections.sort(function (a, b) {
      return slotOrder.indexOf(a.slotKey) - slotOrder.indexOf(b.slotKey);
    });
    return selections;
  }

  function titleFromPreview(catalog, section, id) {
    var rows = catalog[section] || [];
    for (var i = 0; i < rows.length; i++) {
      if (String(rows[i].id) === String(id)) return rows[i].title || id;
    }
    return id;
  }

  function songsToPayload(selections) {
    var out = {};
    selections.forEach(function (pick) {
      if (pick.slotKey && pick.id) out[pick.slotKey] = pick.id;
    });
    return out;
  }

  function findTheme(id) {
    var tid = String(id || "").trim().toLowerCase();
    for (var i = 0; i < PRESET_THEMES.length; i++) {
      if (PRESET_THEMES[i].id === tid) return PRESET_THEMES[i];
    }
    return PRESET_THEMES[0];
  }

  function pptThemePayload(theme) {
    return {
      id: theme.id,
      name: theme.name,
      bg: theme.bg,
      primary: theme.primary,
      accent: theme.accent,
      text: theme.text,
      font: theme.font,
    };
  }

  async function loadPreview() {
    state.massDate = upcomingSundayISO();
    var data = await postJSON("/api/preview", {
      date: state.massDate,
      readings_only: false,
      mass_language: (state.language === "tagalog" || state.language === "cebuano")
        ? state.language
        : "english",
    });
    if (!data.ok) throw new Error(data.error || "Could not load readings.");
    state.preview = data;
    state.songs = buildSongSelections(data, state.language);
    return data;
  }

  function saveDraft() {
    try {
      sessionStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({
          language: state.language,
          themeId: state.themeId,
          celebrant: state.celebrant,
          massDate: state.massDate,
          songs: state.songs,
          includeLeaflet: state.includeLeaflet,
        })
      );
    } catch (_e) { /* ignore */ }
  }

  function restoreDraft() {
    try {
      var raw = sessionStorage.getItem(STORAGE_KEY);
      if (!raw) return false;
      var draft = JSON.parse(raw);
      if (draft.language === "english" || draft.language === "tagalog" || draft.language === "cebuano") {
        state.language = draft.language;
      }
      if (draft.themeId) state.themeId = draft.themeId;
      if (draft.celebrant) state.celebrant = draft.celebrant;
      if (draft.massDate) state.massDate = draft.massDate;
      if (Array.isArray(draft.songs)) state.songs = draft.songs;
      if (typeof draft.includeLeaflet === "boolean") state.includeLeaflet = draft.includeLeaflet;
      sessionStorage.removeItem(STORAGE_KEY);
      return true;
    } catch (_e) {
      return false;
    }
  }

  function scrollPrimaryActionIntoView() {
    var panel = $("lf-gen-modal");
    var actions = panel && panel.querySelector(".lf-gen-actions");
    var target = null;
    var genBtn = $("lf-gen-submit");
    var nextBtn = $("lf-gen-next");
    if (genBtn && !genBtn.hidden) target = genBtn;
    else if (nextBtn && !nextBtn.hidden) target = nextBtn;
    else target = actions;
    if (!target) return;
    var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    try {
      target.scrollIntoView({
        behavior: reduced ? "auto" : "smooth",
        block: "nearest",
        inline: "nearest",
      });
    } catch (_err) {
      try { target.scrollIntoView(); } catch (_err2) { /* ignore */ }
    }
  }

  function setStep(n) {
    state.step = n;
    var panels = document.querySelectorAll("[data-lf-step]");
    panels.forEach(function (panel) {
      var step = Number(panel.getAttribute("data-lf-step"));
      panel.hidden = step !== n;
    });
    var backBtn = $("lf-gen-back");
    var nextBtn = $("lf-gen-next");
    var genBtn = $("lf-gen-submit");
    if (backBtn) backBtn.hidden = n <= 1 || state.generating;
    if (nextBtn) nextBtn.hidden = n >= 5 || state.generating;
    if (genBtn) genBtn.hidden = n !== 5 || state.generating;
    var progress = $("lf-gen-progress");
    if (progress) progress.textContent = "Step " + n + " of 5";
    syncFormFromState();
    requestAnimationFrame(function () {
      scrollPrimaryActionIntoView();
      setTimeout(scrollPrimaryActionIntoView, 120);
    });
  }

  function syncFormFromState() {
    document.querySelectorAll("[data-lf-lang]").forEach(function (btn) {
      var active = btn.getAttribute("data-lf-lang") === state.language;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
    document.querySelectorAll("[data-lf-theme]").forEach(function (card) {
      var active = card.getAttribute("data-lf-theme") === state.themeId;
      card.classList.toggle("is-active", active);
      card.setAttribute("aria-pressed", active ? "true" : "false");
      card.setAttribute("aria-checked", active ? "true" : "false");
    });
    var cel = $("lf-gen-celebrant");
    if (cel && document.activeElement !== cel) cel.value = state.celebrant;
    var leaflet = $("lf-gen-leaflet");
    if (leaflet && document.activeElement !== leaflet) leaflet.checked = !!state.includeLeaflet;
    var dateLabel = state.massDate
      ? formatNiceDate(state.massDate)
      : "this coming Sunday";
    var dateEl = $("lf-gen-date-label");
    if (dateEl) dateEl.textContent = "Recommended for " + dateLabel + " — based on this week's Gospel.";
    var dateEl2 = $("lf-gen-date-label-2");
    if (dateEl2) dateEl2.textContent = dateLabel;
    renderSongList();
  }

  function songListHtml() {
    if (!state.songs.length) {
      return '<li class="lf-gen-songs__empty">Loading song recommendations…</li>';
    }
    return state.songs
      .map(function (pick) {
        return (
          '<li class="lf-gen-songs__item">' +
          '<span class="lf-gen-songs__cat">' + escapeHtml(pick.label) + "</span>" +
          '<span class="lf-gen-songs__title">' + escapeHtml(pick.title || pick.id) + "</span>" +
          "</li>"
        );
      })
      .join("");
  }

  function renderSongList() {
    var html = songListHtml();
    var list = $("lf-gen-songs");
    if (list) list.innerHTML = html;
    var review = $("lf-gen-songs-review");
    if (review) review.innerHTML = html;
  }

  function setStatus(message, kind) {
    var el = $("lf-gen-status");
    if (!el) return;
    el.textContent = message || "";
    el.className = "lf-gen-status" + (kind ? " lf-gen-status--" + kind : "");
    el.hidden = !message;
  }

  function setGenerating(on, message) {
    state.generating = on;
    var overlay = $("lf-gen-busy");
    if (overlay) {
      // Keep loader on document body so it centers on the full viewport.
      if (on && overlay.parentElement !== document.body) {
        document.body.appendChild(overlay);
      }
      overlay.hidden = !on;
    }
    var busyMsg = $("lf-gen-busy-msg");
    if (busyMsg) busyMsg.textContent = message || "Generating your Mass deck…";
    $("lf-gen-back") && ($("lf-gen-back").disabled = on);
    $("lf-gen-next") && ($("lf-gen-next").disabled = on);
    $("lf-gen-submit") && ($("lf-gen-submit").disabled = on);
    $("lf-gen-close") && ($("lf-gen-close").disabled = on);
  }

  function triggerAutoDownload(url, filename) {
    if (!url) return false;
    try {
      var a = document.createElement("a");
      a.href = url;
      a.download = filename || "LiturgyFlow-Mass.pptx";
      a.rel = "noopener";
      a.style.display = "none";
      document.body.appendChild(a);
      a.click();
      a.remove();
      return true;
    } catch (_err) {
      try {
        window.location.href = url;
        return true;
      } catch (_err2) {
        return false;
      }
    }
  }

  function openModal() {
    var backdrop = $("lf-gen-backdrop");
    if (!backdrop) return;
    backdrop.hidden = false;
    document.body.classList.add("lf-gen-open");
    setStatus("");
    setGenerating(false);
    var done = $("lf-gen-done");
    if (done) done.hidden = true;
    var dl = $("lf-gen-download");
    if (dl) dl.hidden = true;
    var dlLeaflet = $("lf-gen-download-leaflet");
    if (dlLeaflet) dlLeaflet.hidden = true;
    state.massDate = upcomingSundayISO();
    var resumed = restoreDraft();
    setStep(resumed ? 5 : 1);
    if (state.step >= 4) {
      refreshSongs().catch(function (err) {
        setStatus(err.message || "Could not load songs.", "error");
      });
    }
  }

  function closeModal() {
    var backdrop = $("lf-gen-backdrop");
    if (!backdrop || state.generating) return;
    backdrop.hidden = true;
    document.body.classList.remove("lf-gen-open");
    setStatus("");
  }

  async function refreshSongs() {
    renderSongList();
    await loadPreview();
    renderSongList();
  }

  async function onLanguageChange(lang) {
    var next = String(lang || "").toLowerCase();
    if (next === "visaya" || next === "bisaya") next = "cebuano";
    if (next !== "english" && next !== "tagalog" && next !== "cebuano") return;
    state.language = next;
    syncFormFromState();
    if (state.step >= 4) {
      try {
        await refreshSongs();
      } catch (err) {
        setStatus(err.message || "Could not refresh songs.", "error");
      }
    }
  }

  async function goNext() {
    setStatus("");
    if (state.step === 1) {
      setStep(2);
      return;
    }
    if (state.step === 2) {
      setStep(3);
      return;
    }
    if (state.step === 3) {
      var cel = $("lf-gen-celebrant");
      state.celebrant = cel ? cel.value.trim() : "";
      if (!state.celebrant) {
        setStatus("Enter the celebrant name.", "error");
        if (cel) cel.focus();
        return;
      }
      setStep(4);
      try {
        await refreshSongs();
      } catch (err) {
        setStatus(err.message || "Could not load Sunday readings.", "error");
      }
      return;
    }
    if (state.step === 4) {
      setStep(5);
    }
  }

  function goBack() {
    if (state.generating || state.step <= 1) return;
    setStatus("");
    setStep(state.step - 1);
  }

  async function runGenerate() {
    if (state.generating) return;
    var cel = $("lf-gen-celebrant");
    state.celebrant = cel ? cel.value.trim() : state.celebrant;
    if (!state.celebrant) {
      setStatus("Enter the celebrant name.", "error");
      setStep(3);
      if (cel) cel.focus();
      return;
    }
    if (!state.songs.length) {
      try {
        await refreshSongs();
      } catch (err) {
        setStatus(err.message || "Could not load songs.", "error");
        return;
      }
    }

    var cfg = landingAutoConfig(state.language);
    var theme = findTheme(state.themeId);
    var leafletEl = $("lf-gen-leaflet");
    state.includeLeaflet = !!(leafletEl && leafletEl.checked);
    var body = {
      date: state.massDate || upcomingSundayISO(),
      celebrant: state.celebrant,
      songs: songsToPayload(state.songs),
      custom_theme: pptThemePayload(theme),
      mass_language: cfg.mass_language,
      our_father_choice: cfg.our_father_choice,
      include_leaflet: state.includeLeaflet,
    };

    setGenerating(true, state.includeLeaflet ? "Building your PowerPoint and leaflet…" : "Building your PowerPoint…");
    setStatus("");
    try {
      var data = await postJSON("/api/demo-generate", body);
      setGenerating(false);
      if (data.pptx_url) {
        try {
          if (window.LiturgyFlowAnalytics && typeof window.LiturgyFlowAnalytics.capture === "function") {
            window.LiturgyFlowAnalytics.capture("demo_deck_generated", {
              mass_date: body.date,
              mass_language: body.mass_language,
              include_leaflet: !!body.include_leaflet,
              slide_count: data.slide_count || null,
              ai_poster_used: !!data.ai_poster_used,
              source: "landing",
            });
          }
        } catch (_analyticsErr) {}
        var readyMsg = "Your Mass deck is ready. Download started.";
        if (data.watermark) {
          readyMsg += " Watermark: " + data.watermark;
        }
        setStatus(readyMsg, "success");
        var dl = $("lf-gen-download");
        if (dl) {
          dl.href = data.pptx_url;
          dl.hidden = false;
        }
        var dlLeaflet = $("lf-gen-download-leaflet");
        if (dlLeaflet) {
          if (data.leaflet_url) {
            dlLeaflet.href = data.leaflet_url;
            dlLeaflet.hidden = false;
          } else {
            dlLeaflet.hidden = true;
          }
        }
        var done = $("lf-gen-done");
        if (done) done.hidden = false;
        $("lf-gen-submit") && ($("lf-gen-submit").hidden = true);
        $("lf-gen-next") && ($("lf-gen-next").hidden = true);
        triggerAutoDownload(data.pptx_url, "LiturgyFlow-Mass.pptx");
        if (data.leaflet_url) {
          setTimeout(function () {
            triggerAutoDownload(data.leaflet_url, "LiturgyFlow-Mass-leaflet.pdf");
          }, 600);
        }
        requestAnimationFrame(scrollPrimaryActionIntoView);
        setTimeout(openAccessPopup, 900);
        return;
      }
      setStatus("Generation finished but no download link was returned.", "error");
    } catch (err) {
      setGenerating(false);
      if (err.status === 429) {
        setStatus(
          err.message ||
            (billingEnabled()
              ? "Free daily generate used. Create your church account to start a 14-day trial."
              : "Free daily generate used. Request unlimited access to keep creating Mass decks."),
          "error"
        );
        openAccessPopup();
        return;
      }
      if (err.status === 401 || err.status === 403) {
        saveDraft();
        setStatus(
          billingEnabled()
            ? "Could not generate right now. Create your church account to unlock full use."
            : "Could not generate right now. Request access for full use.",
          "error"
        );
        openAccessPopup();
        return;
      }
      setStatus(err.message || "Generation failed.", "error");
    }
  }

  function billingEnabled() {
    return !!(window.__LF_BILLING__ && window.__LF_BILLING__.enabled);
  }

  function openAccessPopup() {
    var backdrop = $("lf-access-backdrop");
    if (!backdrop) return;
    var billingBlock = $("lf-gen-access-billing");
    var requestBlock = $("lf-gen-access-request");
    var form = $("lf-gen-access-form");
    var thanks = $("lf-gen-access-thanks");
    var errEl = $("lf-gen-access-err");
    var btn = $("lf-gen-access-submit");
    var title = $("lf-access-title");
    var useBilling = billingEnabled();

    if (billingBlock) billingBlock.hidden = !useBilling;
    if (requestBlock) requestBlock.hidden = !!useBilling;
    if (title) {
      title.textContent = useBilling ? "Start your parish trial" : "Want unlimited generations?";
    }

    if (!useBilling) {
      if (form) {
        form.hidden = false;
        if (!form.dataset.keepValues) form.reset();
      }
      if (thanks) thanks.hidden = true;
      if (errEl) {
        errEl.hidden = true;
        errEl.textContent = "";
      }
      if (btn) btn.disabled = false;
    }

    backdrop.hidden = false;
    document.body.classList.add("lf-access-open");
    if (useBilling) {
      var signup = $("lf-gen-access-signup");
      if (signup) {
        try { signup.focus(); } catch (_e) { /* ignore */ }
      }
      return;
    }
    var nameEl = $("lf-gen-access-name");
    if (nameEl) {
      try { nameEl.focus(); } catch (_e) { /* ignore */ }
    }
  }

  function closeAccessPopup() {
    var backdrop = $("lf-access-backdrop");
    if (!backdrop) return;
    backdrop.hidden = true;
    document.body.classList.remove("lf-access-open");
  }

  async function submitAccessRequest(e) {
    if (e) e.preventDefault();
    var form = $("lf-gen-access-form");
    var thanks = $("lf-gen-access-thanks");
    var errEl = $("lf-gen-access-err");
    var btn = $("lf-gen-access-submit");
    if (!form || !thanks) return;

    var name = ($("lf-gen-access-name") || {}).value || "";
    var email = ($("lf-gen-access-email") || {}).value || "";
    var parish = ($("lf-gen-access-parish") || {}).value || "";
    var message = ($("lf-gen-access-message") || {}).value || "";
    var privacyEl = $("lf-gen-access-privacy");
    var privacyConsent = !!(privacyEl && privacyEl.checked);

    if (errEl) {
      errEl.hidden = true;
      errEl.textContent = "";
    }
    if (!privacyConsent) {
      if (errEl) {
        errEl.textContent = "Please agree to the Privacy Policy and Terms before submitting.";
        errEl.hidden = false;
      }
      if (privacyEl) privacyEl.focus();
      return;
    }
    if (btn) btn.disabled = true;

    try {
      await postJSON("/api/access-request", {
        name: String(name).trim(),
        email: String(email).trim(),
        parish: String(parish).trim(),
        message: String(message).trim(),
        privacy_consent: true,
      });
      form.hidden = true;
      thanks.hidden = false;
    } catch (err) {
      if (errEl) {
        errEl.textContent = err.message || "Could not send your request. Please try again.";
        errEl.hidden = false;
      }
      if (btn) btn.disabled = false;
    }
  }

  var contactLastTrigger = null;

  function openContact(trigger) {
    var backdrop = $("lf-contact-backdrop");
    if (!backdrop) return;
    contactLastTrigger = trigger || document.activeElement;
    var form = $("lf-contact-form");
    var thanks = $("lf-contact-thanks");
    var errEl = $("lf-contact-err");
    var btn = $("lf-contact-submit");
    if (form) {
      form.hidden = false;
      form.reset();
    }
    var started = $("lf-contact-started");
    if (started) started.value = String(Date.now() / 1000);
    if (thanks) thanks.hidden = true;
    if (errEl) {
      errEl.hidden = true;
      errEl.textContent = "";
    }
    if (btn) btn.disabled = false;
    backdrop.hidden = false;
    document.body.classList.add("lf-contact-open");
    var name = $("lf-contact-name");
    if (name) name.focus();
  }

  function closeContact() {
    var backdrop = $("lf-contact-backdrop");
    if (!backdrop) return;
    backdrop.hidden = true;
    document.body.classList.remove("lf-contact-open");
    if (contactLastTrigger && typeof contactLastTrigger.focus === "function") {
      contactLastTrigger.focus();
    }
  }

  async function submitContact(e) {
    if (e) e.preventDefault();
    var form = $("lf-contact-form");
    var thanks = $("lf-contact-thanks");
    var errEl = $("lf-contact-err");
    var btn = $("lf-contact-submit");
    if (!form || !thanks) return;

    var name = ($("lf-contact-name") || {}).value || "";
    var email = ($("lf-contact-email") || {}).value || "";
    var topic = ($("lf-contact-topic") || {}).value || "";
    var message = ($("lf-contact-message") || {}).value || "";
    var website = ($("lf-contact-website") || {}).value || "";
    var startedAt = Number(($("lf-contact-started") || {}).value || 0);
    var privacyEl = $("lf-contact-privacy");
    var privacyConsent = !!(privacyEl && privacyEl.checked);

    if (errEl) {
      errEl.hidden = true;
      errEl.textContent = "";
    }
    if (!privacyConsent) {
      if (errEl) {
        errEl.textContent = "Please agree to the Privacy Policy before sending your message.";
        errEl.hidden = false;
      }
      if (privacyEl) privacyEl.focus();
      return;
    }
    if (btn) btn.disabled = true;

    try {
      await postJSON("/api/contact", {
        name: String(name).trim(),
        email: String(email).trim(),
        topic: String(topic).trim(),
        message: String(message).trim(),
        website: String(website),
        started_at: startedAt,
        privacy_consent: true,
      });
      form.hidden = true;
      thanks.hidden = false;
    } catch (err) {
      if (errEl) {
        errEl.textContent = err.message || "Could not send your message. Please try again.";
        errEl.hidden = false;
      }
      if (btn) btn.disabled = false;
    }
  }

  function bindEvents() {
    var openBtn = $("lf-hero-generate");
    if (openBtn) openBtn.addEventListener("click", openModal);

    var closeBtn = $("lf-gen-close");
    if (closeBtn) closeBtn.addEventListener("click", closeModal);

    var backdrop = $("lf-gen-backdrop");
    if (backdrop) {
      backdrop.addEventListener("click", function (e) {
        if (e.target === backdrop) closeModal();
      });
    }

    document.querySelectorAll("[data-lf-lang]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (btn.disabled || btn.getAttribute("aria-disabled") === "true") return;
        var lang = btn.getAttribute("data-lf-lang");
        if (!lang || lang === "malay") return;
        onLanguageChange(lang);
      });
    });

    document.querySelectorAll("[data-lf-theme]").forEach(function (card) {
      card.addEventListener("click", function () {
        state.themeId = card.getAttribute("data-lf-theme") || "theme1";
        syncFormFromState();
      });
    });

    var leafletToggle = $("lf-gen-leaflet");
    if (leafletToggle) {
      leafletToggle.addEventListener("change", function () {
        state.includeLeaflet = !!leafletToggle.checked;
      });
    }

    var nextBtn = $("lf-gen-next");
    if (nextBtn) nextBtn.addEventListener("click", goNext);

    var backBtn = $("lf-gen-back");
    if (backBtn) backBtn.addEventListener("click", goBack);

    var genBtn = $("lf-gen-submit");
    if (genBtn) genBtn.addEventListener("click", runGenerate);

    var accessForm = $("lf-gen-access-form");
    if (accessForm) accessForm.addEventListener("submit", submitAccessRequest);
    var accessClose = $("lf-access-close");
    if (accessClose) accessClose.addEventListener("click", closeAccessPopup);

    var contactHero = $("lf-hero-contact");
    if (contactHero) {
      contactHero.addEventListener("click", function () {
        openContact(contactHero);
      });
    }
    var contactFoot = $("lf-foot-contact");
    if (contactFoot) {
      contactFoot.addEventListener("click", function () {
        openContact(contactFoot);
      });
    }
    var contactClose = $("lf-contact-close");
    if (contactClose) contactClose.addEventListener("click", closeContact);
    var contactBackdrop = $("lf-contact-backdrop");
    if (contactBackdrop) {
      contactBackdrop.addEventListener("click", function (e) {
        if (e.target === contactBackdrop) closeContact();
      });
    }
    var contactForm = $("lf-contact-form");
    if (contactForm) contactForm.addEventListener("submit", submitContact);

    document.addEventListener("keydown", function (e) {
      if (e.key !== "Escape") return;
      var access = $("lf-access-backdrop");
      // Access popup is X-only — Escape must not dismiss it.
      if (access && !access.hidden) return;
      var contact = $("lf-contact-backdrop");
      if (contact && !contact.hidden) {
        closeContact();
        return;
      }
      var backdrop = $("lf-gen-backdrop");
      if (backdrop && !backdrop.hidden) {
        closeModal();
      }
    });

    if (new URLSearchParams(window.location.search).get("resume") === "1") {
      openModal();
    }

    var contactParams = new URLSearchParams(window.location.search);
    var wantsContact =
      contactParams.get("contact") === "1" ||
      (window.location.hash || "").replace(/^#/, "").toLowerCase() === "contact";
    if (wantsContact) {
      var topic = (contactParams.get("topic") || "").trim();
      var topicEl = $("lf-contact-topic");
      if (topicEl && topic) {
        var opt = topicEl.querySelector('option[value="' + topic.replace(/"/g, "") + '"]');
        if (opt) topicEl.value = topic;
      }
      openContact($("lf-hero-contact") || $("lf-foot-contact"));
      try {
        var clean = new URL(window.location.href);
        clean.searchParams.delete("contact");
        clean.searchParams.delete("topic");
        if ((clean.hash || "").toLowerCase() === "#contact") clean.hash = "";
        window.history.replaceState({}, "", clean.pathname + clean.search + clean.hash);
      } catch (_e) { /* ignore */ }
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    bindEvents();
    state.massDate = upcomingSundayISO();
    var heroDate = $("lf-hero-date");
    if (heroDate) heroDate.textContent = "For " + formatNiceDate(state.massDate);
  });
})();
