import { useEffect, useState } from 'react';

export type Theme = 'light' | 'dark';

export function initialTheme(): Theme {
  try {
    const saved = localStorage.getItem('kyzylorda:theme');
    if (saved === 'dark' || saved === 'light') return saved;
  } catch { /* Storage may be unavailable in a private browser. */ }
  return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

export function useTheme() {
  const [theme, setTheme] = useState<Theme>(initialTheme);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem('kyzylorda:theme', theme); } catch { /* Keep the in-memory choice. */ }
  }, [theme]);
  return { theme, toggleTheme: () => setTheme((v) => v === 'dark' ? 'light' : 'dark') };
}
