'use strict';
const { contextBridge, ipcRenderer } = require('electron');
// No generic IPC, Node object, filesystem, URL or Electron object crosses the bridge.
const call = (action, value) => ipcRenderer.invoke('jarvis-window', action, value);
contextBridge.exposeInMainWorld('jarvisWindow', Object.freeze({
  apiVersion: 1,
  features: Object.freeze({ nativeHUD: true, transparent: true, alwaysOnTop: true,
    sameWindow: true, moveBy: true, shape: true, resize: true, onTopOption: true, bubble: true }),
  setPresentation: value => call('setPresentation', value),
  minimize: () => call('minimize'),
  maximizeToggle: () => call('maximizeToggle'),
  hide: () => call('hide'),
  show: () => call('show'),
  close: () => call('close'),
  moveBy: value => call('moveBy', value),
  resizeBegin: edge => call('resizeBegin', { edge }),
  resizeEnd: () => call('resizeEnd'),
  getState: () => call('getState'),
}));
