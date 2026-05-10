(() => {
  const el = document.getElementById("vanta-bg");
  if (!el || !window.VANTA || !window.VANTA.CLOUDS || !window.THREE) {
    return;
  }

  const effect = window.VANTA.CLOUDS({
    el,
    mouseControls: true,
    touchControls: true,
    gyroControls: false,
    minHeight: 200.00,
    minWidth: 200.00,
    backgroundColor: 0x0,
    skyColor: 0x0,
    cloudColor: 0x1e1e22,
    cloudShadowColor: 0x0,
    sunColor: 0x2050c,
    sunGlareColor: 0x1b3c4d,
    sunlightColor: 0x6e8da4,
    speed: 0.50,
  });

  window.addEventListener("beforeunload", () => {
    if (effect && effect.destroy) effect.destroy();
  });
})();
