const address = document.getElementById('connector-address');
const button = document.getElementById('copy-connector');
const status = document.getElementById('copy-status');

button.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(address.textContent);
    status.textContent = 'Copied.';
  } catch {
    const range = document.createRange();
    range.selectNodeContents(address);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    status.textContent = 'Could not copy automatically. Copy the selected URL.';
  }
});
button.hidden = false;
