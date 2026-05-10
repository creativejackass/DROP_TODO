(() => {
  const quote = document.getElementById("footer-quote");
  if (!quote) {
    return;
  }

  const quotes = [
    "Move files, not friction.",
    "Share the work. Keep the flow.",
    "Large files, light steps.",
    "Every clean transfer buys back time.",
    "Send it once. Let the link do the rest.",
    "Fast handoffs keep good work moving.",
    "Files travel better when the path is simple.",
    "Less waiting, more making.",
    "Keep the transfer simple; keep the day moving.",
    "A good link turns distance into delivery."
  ];

  quote.textContent = quotes[Math.floor(Math.random() * quotes.length)];
})();
