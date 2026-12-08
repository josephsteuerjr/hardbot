import { contextBridge, ipcRenderer } from "electron";
contextBridge.exposeInMainWorld("clean", {
  state: () => ipcRenderer.invoke("clean:state"),
  start: (selected: string[], confirmed: boolean) => ipcRenderer.invoke("clean:start", selected, confirmed),
  window: (action: string) => ipcRenderer.send("clean:window", action),
  progress: (fn: (text: string) => void) => ipcRenderer.on("clean:progress", (_event, text) => fn(text)),
});
