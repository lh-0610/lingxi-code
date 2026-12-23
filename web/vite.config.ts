import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

// 产物是一个脚本加一个样式，由 Python 内联进页面（web_message_view._page_html），不经过任何服务器。
// 别直接跑 `npm run build`：用 `python scripts/web_build.py`，它构建完会顺手记下源码指纹。
export default defineConfig(({ mode }) => ({
  plugins: [react()],
  define: { 'process.env.NODE_ENV': JSON.stringify(mode === 'test' ? 'test' : 'production') },     // 库模式不会自动替换
  build: {
    target: 'chrome140',            // PySide6 6.11 自带的内核
    outDir: '../src/ui/web',
    emptyOutDir: false,
    lib: { entry: 'src/messages/main.tsx', name: 'LingxiMessages', formats: ['iife'], fileName: () => 'messages.js', cssFileName: 'messages' },
  },
  test: { environment: 'jsdom', include: ['src/**/*.test.{ts,tsx}'] },
}));
