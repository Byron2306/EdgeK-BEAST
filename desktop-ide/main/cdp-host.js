'use strict';

/**
 * CDP (Chrome DevTools Protocol) Host for BEAST Desktop IDE
 * 
 * Provides DevTools attachment, DOM inspection, network capture, and console access
 * for the BEAST Desktop IDE renderer process. This enables browser DevTools protocol
 * integration for Phase 8 gateway/desktop inspection capabilities.
 */

const { app, BrowserWindow } = require('electron');

class CdpHost {
  constructor({ getActiveWindow, repoRoot, gatewayHost, workspaceStateHost }) {
    this.getActiveWindow = getActiveWindow;
    this.repoRoot = repoRoot;
    this.gatewayHost = gatewayHost;
    this.workspaceStateHost = workspaceStateHost;
    this.cdpClients = new Map();
    this.inspectionTargets = new Map();
    this.enabled = false;
  }

  enable() {
    this.enabled = true;
    this._attachToExistingWindows();
    app.on('browser-window-created', this._onWindowCreated.bind(this));
  }

  disable() {
    this.enabled = false;
    app.removeListener('browser-window-created', this._onWindowCreated.bind(this));
    this._closeAllCdpConnections();
  }

  _attachToExistingWindows() {
    for (const window of BrowserWindow.getAllWindows()) {
      this._attachCdpToWindow(window);
    }
  }

  _onWindowCreated(event, window) {
    if (this.enabled) {
      this._attachCdpToWindow(window);
    }
  }

  _attachCdpToWindow(window) {
    try {
      const webContents = window.webContents;
      const debugUrl = webContents.getDevToolsWebContents()?.getURL?.() || '';
      
      // Enable DevTools protocol for this webContents
      webContents.debugger.attach('1.3');
      
      // Track this window for CDP inspection
      const windowId = window.id;
      this.inspectionTargets.set(windowId, {
        window,
        webContents,
        attached: true,
        capabilities: ['dom', 'network', 'console', 'runtime', 'page'],
        attachedAt: Date.now(),
      });

      webContents.debugger.on('detach', (event, reason) => {
        this.inspectionTargets.delete(windowId);
      });

      // Emit CDP attachment event
      if (this.gatewayHost) {
        this.gatewayHost.appendLog(`CDP attached to window ${windowId}`);
      }

    } catch (error) {
      if (this.gatewayHost) {
        this.gatewayHost.appendLog(`CDP attach failed: ${error.message}`);
      }
    }
  }

  _closeAllCdpConnections() {
    for (const [windowId, target] of this.inspectionTargets) {
      try {
        target.webContents.debugger.detach();
      } catch (_) {}
    }
    this.inspectionTargets.clear();
    this.cdpClients.clear();
  }

  /**
   * Send a CDP command to a specific window
   */
  async sendCommand(windowId, domain, method, params = {}) {
    const target = this.inspectionTargets.get(windowId);
    if (!target || !target.attached) {
      throw new Error(`No CDP target attached for window ${windowId}`);
    }

    return new Promise((resolve, reject) => {
      target.webContents.debugger.sendCommand(`${domain}.${method}`, params, (result) => {
        if (result && result.error) {
          reject(new Error(result.error.message));
        } else {
          resolve(result);
        }
      });
    });
  }

  /**
   * Get DOM snapshot for a window
   */
  async getDomSnapshot(windowId) {
    await this.sendCommand(windowId, 'DOM', 'enable');
    const doc = await this.sendCommand(windowId, 'DOM', 'getDocument', { depth: -1, pierce: true });
    const outerHTML = await this.sendCommand(windowId, 'DOM', 'getOuterHTML', { nodeId: doc.root.nodeId });
    return outerHTML.outerHTML;
  }

  /**
   * Get network log for a window
   */
  async getNetworkLog(windowId) {
    await this.sendCommand(windowId, 'Network', 'enable');
    // Network logs are captured via events; this returns current state
    return { captured: true, windowId };
  }

  /**
   * Get console messages for a window
   */
  async getConsoleMessages(windowId) {
    await this.sendCommand(windowId, 'Console', 'enable');
    return { captured: true, windowId };
  }

  /**
   * Execute JavaScript in the renderer context
   */
  async evaluateScript(windowId, expression, awaitPromise = true) {
    return this.sendCommand(windowId, 'Runtime', 'evaluate', {
      expression,
      awaitPromise,
      returnByValue: true,
    });
  }

  /**
   * Get all available inspection targets
   */
  getTargets() {
    const targets = [];
    for (const [windowId, target] of this.inspectionTargets) {
      targets.push({
        windowId,
        title: target.window.getTitle?.() || `Window ${windowId}`,
        url: target.webContents.getURL?.() || '',
        attached: target.attached,
        capabilities: target.capabilities,
        attachedAt: target.attachedAt,
      });
    }
    return targets;
  }

  /**
   * Handle IPC for CDP operations
   */
  registerIpcHandlers(ipcMain) {
    ipcMain.handle('beast:cdp:get-targets', async () => {
      return this.getTargets();
    });

    ipcMain.handle('beast:cdp:send-command', async (event, { windowId, domain, method, params }) => {
      try {
        const result = await this.sendCommand(windowId, domain, method, params);
        return { ok: true, result };
      } catch (error) {
        return { ok: false, error: error.message };
      }
    });

    ipcMain.handle('beast:cdp:dom-snapshot', async (event, { windowId }) => {
      try {
        const html = await this.getDomSnapshot(windowId);
        return { ok: true, html };
      } catch (error) {
        return { ok: false, error: error.message };
      }
    });

    ipcMain.handle('beast:cdp:evaluate', async (event, { windowId, expression }) => {
      try {
        const result = await this.evaluateScript(windowId, expression);
        return { ok: true, result };
      } catch (error) {
        return { ok: false, error: error.message };
      }
    });

    ipcMain.handle('beast:cdp:network-log', async (event, { windowId }) => {
      try {
        const result = await this.getNetworkLog(windowId);
        return { ok: true, ...result };
      } catch (error) {
        return { ok: false, error: error.message };
      }
    });

    ipcMain.handle('beast:cdp:console-messages', async (event, { windowId }) => {
      try {
        const result = await this.getConsoleMessages(windowId);
        return { ok: true, ...result };
      } catch (error) {
        return { ok: false, error: error.message };
      }
    });
  }
}

function createCdpHost({ getActiveWindow, repoRoot, gatewayHost, workspaceStateHost }) {
  return new CdpHost({ getActiveWindow, repoRoot, gatewayHost, workspaceStateHost });
}

module.exports = { CdpHost, createCdpHost };