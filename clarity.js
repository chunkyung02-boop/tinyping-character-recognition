(() => {
  const projectId = document.currentScript?.dataset.clarityProject;
  const settings = document.getElementById("claritySettings");
  const consent = document.getElementById("clarityConsent");
  if (!projectId || !settings || !consent) return;

  const consentKey = "tiniping-adult-intro-clarity";
  let loaded = false;

  function loadClarity() {
    if (loaded) return;
    loaded = true;
    history.replaceState(history.state, "", location.pathname);
    window.clarity = window.clarity || function (...args) {
      (window.clarity.q ||= []).push(args);
    };
    window.clarity("consentv2", { ad_Storage: "denied", analytics_Storage: "granted" });
    const script = document.createElement("script");
    script.async = true;
    script.referrerPolicy = "no-referrer";
    script.src = `https://www.clarity.ms/tag/${encodeURIComponent(projectId)}`;
    document.head.append(script);
  }

  function stopClarity() {
    if (!loaded) return;
    window.clarity("consentv2", { ad_Storage: "denied", analytics_Storage: "denied" });
    location.reload();
  }

  try {
    consent.checked = localStorage.getItem(consentKey) === "granted";
  } catch {
    consent.checked = false;
  }
  settings.hidden = false;
  if (consent.checked) loadClarity();
  consent.addEventListener("change", () => {
    try {
      localStorage.setItem(consentKey, consent.checked ? "granted" : "denied");
    } catch {
      // 현재 페이지에서만 선택을 적용합니다.
    }
    if (consent.checked) loadClarity();
    else stopClarity();
  });
  window.addEventListener("storage", (event) => {
    if ((event.key === consentKey || event.key === null) && event.newValue !== "granted") stopClarity();
  });
})();
