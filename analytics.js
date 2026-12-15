(() => {
  const id = document.currentScript?.dataset.measurementId;
  const consent = document.getElementById("analyticsConsent");
  const settings = document.getElementById("analyticsSettings");
  const startLink = document.getElementById("startScanner");
  const currentUrl = new URL(location.href);
  const source = currentUrl.searchParams;
  const page = new URL(startLink ? currentUrl.pathname : "/", currentUrl.origin);
  const debug = source.get("analytics_debug") === "1";
  for (const key of ["utm_source", "utm_medium", "utm_campaign", "utm_content"]) {
    const value = source.get(key);
    if (value && /^[a-z][a-z0-9_-]{0,63}$/i.test(value)) page.searchParams.set(key, value);
  }
  if (startLink) {
    const destination = new URL(startLink.href);
    destination.search = page.search;
    if (debug) destination.searchParams.set("analytics_debug", "1");
    startLink.href = destination.href;
  }
  if (!id || !consent || !settings) return;

  const savedConsent = "tiniping-analytics-consent-v2";
  const legacyAppConsent = "tiniping-analytics-consent";
  const disabled = `ga-disable-${id}`;
  const events = new Set(["scan_started", "scan_completed", "scan_failed"]);
  const context = {
    page_location: page.href,
    page_referrer: "",
    page_title: startLink ? "Tiniping 소개" : "Tiniping Classifier",
  };
  if (document.referrer) context.page_referrer = new URL(document.referrer).origin + "/";
  if (debug) context.debug_mode = true;
  let initialized = false;

  function updateConsent() {
    window[disabled] = !consent.checked;
    if (!consent.checked || initialized) return;
    initialized = true;
    window.dataLayer = window.dataLayer || [];
    window.gtag = function () { window.dataLayer.push(arguments); };
    window.gtag("set", "linker", {
      domains: ["chunkyung02-boop.github.io", "kucanto.tail773639.ts.net"],
      accept_incoming: true,
    });
    window.gtag("js", new Date());
    window.gtag("config", id, {
      ...context,
      send_page_view: false,
      allow_google_signals: false,
      allow_ad_personalization_signals: false,
    });
    window.gtag("event", "page_view", context);
    if (startLink) window.gtag("event", "intro_view", context);

    const tag = document.createElement("script");
    tag.async = true;
    tag.src = "https://www.googletagmanager.com/gtag/js?id=" + encodeURIComponent(id);
    document.head.append(tag);
  }

  function readConsent() {
    try {
      const choice = localStorage.getItem(savedConsent);
      if (choice !== null) return choice === "granted";
      return !startLink && localStorage.getItem(legacyAppConsent) === "granted";
    } catch {
      return false;
    }
  }
  consent.checked = readConsent();
  settings.hidden = false;
  updateConsent();
  consent.addEventListener("change", () => {
    try {
      localStorage.setItem(savedConsent, consent.checked ? "granted" : "denied");
    } catch {
      // 저장 공간을 사용할 수 없어도 현재 페이지에는 동의 선택을 적용합니다.
    }
    updateConsent();
  });
  window.addEventListener("storage", (event) => {
    if (event.key !== savedConsent && event.key !== null) return;
    consent.checked = readConsent();
    updateConsent();
  });

  if (startLink) {
    startLink.addEventListener("click", (event) => {
      if (!initialized || !consent.checked || event.defaultPrevented) return;
      if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey ||
          startLink.origin !== location.origin) {
        window.gtag("event", "intro_cta_clicked", context);
        return;
      }
      event.preventDefault();
      const openScanner = () => {
        clearTimeout(timer);
        location.assign(startLink.href);
      };
      const timer = setTimeout(openScanner, 500);
      window.gtag("event", "intro_cta_clicked", { ...context, event_callback: openScanner });
    });
    return;
  }

  window.tinipingAnalytics = {
    track(eventName) {
      if (initialized && consent.checked && events.has(eventName)) {
        window.gtag("event", eventName, context);
      }
    },
  };
})();
