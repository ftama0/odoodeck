<script setup lang="ts">
import { getCurrentWindow } from "@tauri-apps/api/window";
import { Bell, Minus, Search, Square, X } from "lucide-vue-next";

const win = getCurrentWindow();
</script>

<template>
  <header class="titlebar" data-tauri-drag-region>
    <div class="left" data-tauri-drag-region>
      <span class="logo" aria-hidden="true">O</span>
      <span class="name" data-tauri-drag-region>OdooDeck</span>
    </div>
    <div class="center" data-tauri-drag-region>
      <!-- Command palette (Ctrl K) arrives in M5; the slot is reserved so the layout does not move. -->
      <button type="button" class="search" disabled title="Command palette arrives in a later milestone">
        <Search :size="14" />
        <span>Search projects or run a command</span>
        <kbd>Ctrl K</kbd>
      </button>
    </div>
    <div class="right">
      <button type="button" class="icon" aria-label="Notifications"><Bell :size="15" /></button>
      <button type="button" class="winbtn" aria-label="Minimize" @click="win.minimize()"><Minus :size="15" /></button>
      <button type="button" class="winbtn" aria-label="Maximize" @click="win.toggleMaximize()">
        <Square :size="12" />
      </button>
      <button type="button" class="winbtn close" aria-label="Close to tray" @click="win.hide()">
        <X :size="16" />
      </button>
    </div>
  </header>
</template>

<style scoped>
.titlebar {
  display: grid;
  grid-template-columns: 1fr minmax(320px, 440px) 1fr;
  align-items: center;
  height: 44px;
  padding-left: 14px;
  background: var(--bg-chrome);
  border-bottom: 1px solid var(--border);
}
.left {
  display: flex;
  align-items: center;
  gap: 9px;
}
.logo {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 6px;
  background: var(--accent);
  color: #fff;
  font-size: 12px;
  font-weight: 700;
}
.name {
  font-weight: 600;
}
.search {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  height: 30px;
  padding: 0 10px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius);
  background: var(--bg);
  color: var(--text-muted);
  cursor: default;
}
.search span {
  flex: 1;
  text-align: left;
}
kbd {
  font-family: inherit;
  font-size: 11px;
  padding: 1px 6px;
  border: 1px solid var(--border-strong);
  border-radius: 5px;
  background: var(--bg-chrome);
}
.right {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  height: 100%;
}
.icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  margin-right: 6px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-3);
}
.winbtn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 46px;
  height: 100%;
  border: 0;
  background: transparent;
  color: var(--text-2);
}
.winbtn:hover,
.icon:hover {
  background: var(--bg-hover);
}
.winbtn.close:hover {
  background: #e81123;
  color: #fff;
}
</style>
