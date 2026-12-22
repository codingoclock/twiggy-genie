// Copy-to-clipboard for the one-time token box.
document.querySelectorAll("[data-copy]").forEach((button) => {
  button.addEventListener("click", async () => {
    const target = document.querySelector(button.dataset.copy);
    await navigator.clipboard.writeText(target.textContent.trim());
    button.textContent = "Copied";
  });
});
