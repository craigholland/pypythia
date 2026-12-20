const invoke = window.__TAURI__.core.invoke;
const el = id => document.getElementById(id);
let connected = false, busy = false, run = "", smoke = "";
async function act(action) {
  if (busy) return;
  busy = true;
  try {
    if (action === "submit") run = "ui-" + crypto.randomUUID();
    const snapshot = await invoke("operate", {action, id:run});
    connected = true;
    el("status").textContent = "Backend " + snapshot.pid + "   /   " + snapshot.workers.length +
      " workers   /   " + (snapshot.extension ? "Extension enabled" : "Public only");
    el("submit").disabled = false;
    const item = snapshot.runs[0];
    if (item) {
      el("name").textContent = item.id;
      el("count").textContent = item.state + "   /   " + item.done + " of " + item.total + " batches committed";
      document.querySelector("progress").value = item.done / item.total;
    }
    if (smoke && action === "submit") await invoke("observed",{value:snapshot});
  } catch (e) {
    el("status").textContent = String(e);
    if (smoke) await invoke("observed",{value:{error:String(e)}});
  } finally {busy = false;}
}
el("start").onclick = () => act("start");
el("submit").onclick = () => act("submit");
el("detach").onclick = () => {
  connected = false;
  el("submit").disabled = true;
  el("status").textContent = "Disconnected";
};
(async () => {
  smoke = await invoke("smoke");
  await act("start");
  if (smoke && connected) await act("submit");
  setInterval(() => {if (connected) act("status");}, 1000);
})();
