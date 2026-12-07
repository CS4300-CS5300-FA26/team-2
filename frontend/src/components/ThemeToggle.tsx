import { useEffect, useState } from "react";
import Button from "./Button";

type Theme = "light" | "dark";
const KEY = "pathfinder-theme";

function initialTheme(): Theme {
  try {
    const saved = localStorage.getItem(KEY);
    if (saved === "light" || saved === "dark") return saved;
  } catch { /* storage blocked: fall through to the OS preference */ }
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

/** Apply a saved choice before first paint (called from main.tsx) so there is no flash. */
export function applySavedTheme() {
  try {
    const saved = localStorage.getItem(KEY);
    if (saved === "light" || saved === "dark") document.documentElement.dataset.theme = saved;
  } catch { /* ignore */ }
}

export default function ThemeToggle() {
  const [theme, setTheme] = useState<Theme>(initialTheme);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);
  const next: Theme = theme === "dark" ? "light" : "dark";
  const choose = () => {
    setTheme(next);
    try { localStorage.setItem(KEY, next); } catch { /* choice just won't persist */ }
  };
  return (
    <Button size="sm" variant="ghost" className="theme-toggle" onClick={choose} aria-label={`Switch to ${next} mode`} title={`Switch to ${next} mode`}>
      {theme === "dark" ? "☀️" : "🌙"}
    </Button>
  );
}
