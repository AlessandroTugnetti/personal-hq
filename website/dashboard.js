const storageKey = 'utilities-dashboard.private-url';
const form = document.querySelector('#dashboard-form');
const input = document.querySelector('#dashboard-url');
const forget = document.querySelector('#forget-dashboard');
const message = document.querySelector('#dashboard-message');

input.disabled = false;
form.querySelector('button[type="submit"]').disabled = false;

try {
  input.value = localStorage.getItem(storageKey) || '';
  forget.hidden = !input.value;
} catch {
  // The form also works in browsers that disable local storage.
}

form.addEventListener('submit', (event) => {
  event.preventDefault();
  let address;
  try {
    address = new URL(input.value);
    if (address.protocol !== 'https:' || address.username || address.password ||
        address.search || address.hash) {
      throw new Error();
    }
  } catch {
    message.textContent = 'Enter an HTTPS dashboard URL without credentials or query parameters.';
    return;
  }
  try {
    localStorage.setItem(storageKey, address.href);
  } catch {
    // Opening the dashboard does not depend on local storage.
  }
  window.location.assign(address.href);
});

forget.addEventListener('click', () => {
  try {
    localStorage.removeItem(storageKey);
  } catch {
    message.textContent = 'This browser did not allow access to the saved address.';
    return;
  }
  input.value = '';
  forget.hidden = true;
  message.textContent = 'Saved address cleared.';
  input.focus();
});
