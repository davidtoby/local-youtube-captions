(() => {
  const modes = ["both", "zh", "en"];
  const languages = ["en", "zh"];
  const colors = { en: "#ffffff", zh: "#ffedb9" };
  const minScale = 60;
  const maxScale = 160;
  const clamp = (value, min, max) => Math.max(min, Math.min(max, value));

  function normalize(value = {}) {
    const position = value?.position;
    const profiles = Object.fromEntries(modes.map((mode) => [mode, Object.fromEntries(
      languages.map((language) => {
        const style = value?.profiles?.[mode]?.[language];
        return [language, {
          scale: Number.isFinite(style?.scale) ? clamp(style.scale, minScale, maxScale) : 100,
          color: typeof style?.color === "string" && /^#[a-f\d]{6}$/i.test(style.color)
            ? style.color.toLowerCase() : colors[language],
        }];
      }),
    )]));
    return {
      mode: modes.includes(value?.mode) ? value.mode : "both",
      profiles,
      position: {
        x: Number.isFinite(position?.x) ? clamp(position.x, 0, 100) : 50,
        bottom: Number.isFinite(position?.bottom) ? clamp(position.bottom, 0, 100) : 13,
      },
    };
  }

  globalThis.CaptionAppearance = { key: "subtitleAppearance", modes, languages, clamp, normalize };
})();
