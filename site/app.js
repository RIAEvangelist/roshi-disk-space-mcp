(function () {
  "use strict";

  var SUPPORTED = ["en", "es", "fr", "de", "ja", "zh", "ko", "pt", "ar", "hi"];
  var STORAGE_KEY = "roshi_disk_site_lang";

  var STRINGS = {
    en: {
      skip_to_main: "Skip to main content",
      nav_overview: "Overview",
      nav_safety: "Safety & Intranet",
      nav_tools: "MCP Tools & CLI",
      nav_github: "GitHub ↗",
      lang_label: "Language",
      quick_start: "Quick Start",
      observatory_heading: "Interactive Gravity-Well Storage Observatory",
      cta_safety: "v0.1.1 Safety & Intranet mDNS",
      cta_tools: "16 MCP Tools & CLI",
      cta_github: "GitHub Repository ↗",
      mcp_config_heading: "MCP Configuration",
      cli_quickstart_heading: "CLI Quickstart",
      all_tools_heading: "All 16 MCP Tools",
      col_tool: "Tool",
      col_purpose: "Purpose",
      footer_note: "Roshi's Disk Space MCP v0.1.1 · MIT License · 100% Local-First",
      lang_announced: "Language switched to English"
    },
    es: {
      skip_to_main: "Saltar al contenido principal",
      nav_overview: "Resumen",
      nav_safety: "Seguridad e Intranet",
      nav_tools: "Herramientas MCP y CLI",
      nav_github: "GitHub ↗",
      lang_label: "Idioma",
      quick_start: "Inicio rápido",
      observatory_heading: "Observatorio interactivo Gravity-Well de almacenamiento",
      cta_safety: "v0.1.1 Seguridad e Intranet mDNS",
      cta_tools: "16 Herramientas MCP y CLI",
      cta_github: "Repositorio en GitHub ↗",
      mcp_config_heading: "Configuración MCP",
      cli_quickstart_heading: "Inicio rápido CLI",
      all_tools_heading: "Las 16 herramientas MCP",
      col_tool: "Herramienta",
      col_purpose: "Propósito",
      footer_note: "Roshi's Disk Space MCP v0.1.1 · Licencia MIT · 100% Local",
      lang_announced: "Idioma cambiado a español"
    },
    fr: {
      skip_to_main: "Aller au contenu principal",
      nav_overview: "Aperçu",
      nav_safety: "Sécurité et Intranet",
      nav_tools: "Outils MCP et CLI",
      nav_github: "GitHub ↗",
      lang_label: "Langue",
      quick_start: "Démarrage rapide",
      observatory_heading: "Observatoire interactif Gravity-Well du stockage",
      cta_safety: "v0.1.1 Sécurité et Intranet mDNS",
      cta_tools: "16 Outils MCP et CLI",
      cta_github: "Dépôt GitHub ↗",
      mcp_config_heading: "Configuration MCP",
      cli_quickstart_heading: "Démarrage rapide CLI",
      all_tools_heading: "Les 16 outils MCP",
      col_tool: "Outil",
      col_purpose: "Rôle",
      footer_note: "Roshi's Disk Space MCP v0.1.1 · Licence MIT · 100 % Local",
      lang_announced: "Langue définie sur le français"
    },
    de: {
      skip_to_main: "Direkt zum Hauptinhalt",
      nav_overview: "Übersicht",
      nav_safety: "Sicherheit & Intranet",
      nav_tools: "MCP-Tools & CLI",
      nav_github: "GitHub ↗",
      lang_label: "Sprache",
      quick_start: "Schnellstart",
      observatory_heading: "Interaktives Gravity-Well-Speicherobservatorium",
      cta_safety: "v0.1.1 Sicherheit & Intranet-mDNS",
      cta_tools: "16 MCP-Tools & CLI",
      cta_github: "GitHub-Repository ↗",
      mcp_config_heading: "MCP-Konfiguration",
      cli_quickstart_heading: "CLI-Schnellstart",
      all_tools_heading: "Alle 16 MCP-Tools",
      col_tool: "Tool",
      col_purpose: "Funktion",
      footer_note: "Roshi's Disk Space MCP v0.1.1 · MIT-Lizenz · 100 % Lokal",
      lang_announced: "Sprache auf Deutsch umgestellt"
    },
    ja: {
      skip_to_main: "メインコンテンツへ移動",
      nav_overview: "概要",
      nav_safety: "安全性とイントラネット",
      nav_tools: "MCP ツール & CLI",
      nav_github: "GitHub ↗",
      lang_label: "言語",
      quick_start: "クイックスタート",
      observatory_heading: "対話型 Gravity-Well ストレージ観測所",
      cta_safety: "v0.1.1 安全性と Intranet mDNS",
      cta_tools: "16 個の MCP ツール & CLI",
      cta_github: "GitHub リポジトリ ↗",
      mcp_config_heading: "MCP 設定",
      cli_quickstart_heading: "CLI クイックスタート",
      all_tools_heading: "全 16 個の MCP ツール",
      col_tool: "ツール",
      col_purpose: "用途",
      footer_note: "Roshi's Disk Space MCP v0.1.1 · MIT ライセンス · 100% ローカルファースト",
      lang_announced: "言語を日本語に切り替えました"
    },
    zh: {
      skip_to_main: "跳至主要内容",
      nav_overview: "概览",
      nav_safety: "安全与局域网",
      nav_tools: "MCP 工具与 CLI",
      nav_github: "GitHub ↗",
      lang_label: "语言",
      quick_start: "快速开始",
      observatory_heading: "交互式 Gravity-Well 存储观测台",
      cta_safety: "v0.1.1 安全机制与局域网 mDNS",
      cta_tools: "16 个 MCP 工具与 CLI",
      cta_github: "GitHub 仓库 ↗",
      mcp_config_heading: "MCP 配置",
      cli_quickstart_heading: "CLI 快速上手",
      all_tools_heading: "全部 16 个 MCP 工具",
      col_tool: "工具",
      col_purpose: "用途",
      footer_note: "Roshi's Disk Space MCP v0.1.1 · MIT 许可 · 100% 本地优先",
      lang_announced: "语言已切换为简体中文"
    },
    ko: {
      skip_to_main: "본문으로 건너뛰기",
      nav_overview: "개요",
      nav_safety: "보안 및 인트라넷",
      nav_tools: "MCP 도구 및 CLI",
      nav_github: "GitHub ↗",
      lang_label: "언어",
      quick_start: "빠른 시작",
      observatory_heading: "대화형 Gravity-Well 스토리지 관측소",
      cta_safety: "v0.1.1 보안 및 인트라넷 mDNS",
      cta_tools: "16개 MCP 도구 및 CLI",
      cta_github: "GitHub 저장소 ↗",
      mcp_config_heading: "MCP 설정",
      cli_quickstart_heading: "CLI 빠른 시작",
      all_tools_heading: "전체 16개 MCP 도구",
      col_tool: "도구",
      col_purpose: "설명",
      footer_note: "Roshi's Disk Space MCP v0.1.1 · MIT 라이선스 · 100% 로컬 우선",
      lang_announced: "언어가 한국어로 변경되었습니다"
    },
    pt: {
      skip_to_main: "Ir para o conteúdo principal",
      nav_overview: "Visão geral",
      nav_safety: "Segurança e Intranet",
      nav_tools: "Ferramentas MCP e CLI",
      nav_github: "GitHub ↗",
      lang_label: "Idioma",
      quick_start: "Início rápido",
      observatory_heading: "Observatório Interativo Gravity-Well de Armazenamento",
      cta_safety: "v0.1.1 Segurança e Intranet mDNS",
      cta_tools: "16 Ferramentas MCP e CLI",
      cta_github: "Repositório GitHub ↗",
      mcp_config_heading: "Configuração MCP",
      cli_quickstart_heading: "Guia Rápido CLI",
      all_tools_heading: "Todas as 16 Ferramentas MCP",
      col_tool: "Ferramenta",
      col_purpose: "Finalidade",
      footer_note: "Roshi's Disk Space MCP v0.1.1 · Licença MIT · 100% Local",
      lang_announced: "Idioma alterado para português"
    },
    ar: {
      skip_to_main: "تخطي إلى المحتوى الرئيسي",
      nav_overview: "نظرة عامة",
      nav_safety: "الأمان والشبكة المحلية",
      nav_tools: "أدوات MCP وCLI",
      nav_github: "GitHub ↗",
      lang_label: "اللغة",
      quick_start: "البدء السريع",
      observatory_heading: "مرصد Gravity-Well التفاعلي للتخزين",
      cta_safety: "v0.1.1 الأمان وmDNS المحلي",
      cta_tools: "16 أداة MCP وCLI",
      cta_github: "مستودع GitHub ↗",
      mcp_config_heading: "إعداد MCP",
      cli_quickstart_heading: "البدء السريع لـ CLI",
      all_tools_heading: "جميع أدوات MCP الـ 16",
      col_tool: "الأداة",
      col_purpose: "الوصف",
      footer_note: "Roshi's Disk Space MCP v0.1.1 · رخصة MIT · محلي 100%",
      lang_announced: "تم تغيير اللغة إلى العربية"
    },
    hi: {
      skip_to_main: "मुख्य सामग्री पर जाएँ",
      nav_overview: "सारांश",
      nav_safety: "सुरक्षा और इंट्रानेट",
      nav_tools: "MCP टूल्स और CLI",
      nav_github: "GitHub ↗",
      lang_label: "भाषा",
      quick_start: "त्वरित प्रारंभ",
      observatory_heading: "इंटरएक्टिव Gravity-Well स्टोरेज वेधशाला",
      cta_safety: "v0.1.1 सुरक्षा और इंट्रानेट mDNS",
      cta_tools: "16 MCP टूल्स और CLI",
      cta_github: "GitHub रिपॉजिटरी ↗",
      mcp_config_heading: "MCP कॉन्फ़िगरेशन",
      cli_quickstart_heading: "CLI त्वरित प्रारंभ",
      all_tools_heading: "सभी 16 MCP टूल्स",
      col_tool: "टूल",
      col_purpose: "उद्देश्य",
      footer_note: "Roshi's Disk Space MCP v0.1.1 · MIT लाइसेंस · 100% लोकल-फर्स्ट",
      lang_announced: "भाषा हिंदी में बदल दी गई"
    }
  };

  function normalizeLocale(raw) {
    if (!raw) return "";
    var s = String(raw).trim();
    if (!s) return "";
    if (typeof Intl !== "undefined" && typeof Intl.Locale === "function") {
      try {
        var loc = new Intl.Locale(s);
        var base = String(loc.language || "").toLowerCase();
        if (SUPPORTED.indexOf(base) !== -1) return base;
      } catch (_e) {}
    }
    var shortCode = s.toLowerCase().split(/[-_]/)[0];
    return SUPPORTED.indexOf(shortCode) !== -1 ? shortCode : "";
  }

  function detectLocale() {
    try {
      var params = new URLSearchParams(window.location.search || "");
      var qp = normalizeLocale(params.get("lang"));
      if (qp) return qp;
    } catch (_e) {}
    try {
      var saved = normalizeLocale(window.localStorage.getItem(STORAGE_KEY));
      if (saved) return saved;
    } catch (_e) {}
    var navList = Array.isArray(navigator.languages) && navigator.languages.length
      ? navigator.languages
      : [navigator.language || navigator.userLanguage || "en"];
    for (var i = 0; i < navList.length; i++) {
      var norm = normalizeLocale(navList[i]);
      if (norm) return norm;
    }
    return "en";
  }

  function applyLocale(lang, persist, announce) {
    var code = normalizeLocale(lang) || "en";
    var dict = STRINGS[code] || STRINGS.en;
    document.documentElement.lang = code;
    document.documentElement.dir = code === "ar" ? "rtl" : "ltr";

    if (persist) {
      try {
        window.localStorage.setItem(STORAGE_KEY, code);
      } catch (_e) {}
    }

    var nodes = document.querySelectorAll("[data-i18n]");
    for (var i = 0; i < nodes.length; i++) {
      var key = nodes[i].getAttribute("data-i18n");
      if (key && dict[key]) {
        nodes[i].textContent = dict[key];
      }
    }

    var sel = document.getElementById("roshiLangSelect");
    if (sel) {
      sel.value = code;
      sel.setAttribute("aria-label", dict.lang_label || "Language");
    }

    if (announce) {
      var live = document.getElementById("siteLangStatus");
      if (live) live.textContent = dict.lang_announced || "";
    }
  }

  function init() {
    var code = detectLocale();
    var hasParam = false;
    try {
      hasParam = !!(new URLSearchParams(window.location.search || "").get("lang"));
    } catch (_e) {}
    applyLocale(code, hasParam, false);

    var sel = document.getElementById("roshiLangSelect");
    if (sel) {
      sel.addEventListener("change", function () {
        applyLocale(sel.value, true, true);
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
