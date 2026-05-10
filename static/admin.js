(() => {
  const selectAll = document.getElementById("select-all-transfers");
  const bulkButton = document.getElementById("bulk-delete-button");
  const bulkCount = document.getElementById("bulk-delete-count");
  const checks = Array.from(document.querySelectorAll(".transfer-select"));

  if (!selectAll || !bulkButton || !bulkCount) {
    return;
  }

  const updateBulkState = () => {
    const selected = checks.filter((check) => check.checked).length;
    bulkButton.disabled = selected === 0;
    bulkCount.textContent = selected === 0
      ? "No transfers selected"
      : `${selected} transfer${selected === 1 ? "" : "s"} selected`;
    selectAll.checked = selected > 0 && selected === checks.length;
    selectAll.indeterminate = selected > 0 && selected < checks.length;
  };

  selectAll.addEventListener("change", () => {
    for (const check of checks) {
      check.checked = selectAll.checked;
    }
    updateBulkState();
  });

  for (const check of checks) {
    check.addEventListener("change", updateBulkState);
  }

  updateBulkState();
})();
