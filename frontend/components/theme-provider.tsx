"use client";

import { ThemeProvider as NextThemesProvider } from "next-themes";
import { Monitor, Moon, Sun } from "lucide-react";
import * as React from "react";
import { useTheme } from "next-themes";

import { Button } from "@/components/ui/primitives";

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  return (
    <NextThemesProvider
      attribute="class"
      defaultTheme="system"
      enableSystem
      disableTransitionOnChange
    >
      {children}
    </NextThemesProvider>
  );
}

/**
 * Three-state toggle rather than a binary switch: reviewers work long sessions across
 * different lighting, and "follow the OS" is the setting most of them actually want.
 */
export function ThemeToggle() {
  const { theme, setTheme } = useTheme();
  const [mounted, setMounted] = React.useState(false);

  // Rendering the icon before mount would flash the wrong one, because the resolved
  // theme is not known on the server.
  React.useEffect(() => setMounted(true), []);

  const next = theme === "light" ? "dark" : theme === "dark" ? "system" : "light";
  const Icon = theme === "light" ? Sun : theme === "dark" ? Moon : Monitor;

  return (
    <Button
      variant="ghost"
      size="icon"
      onClick={() => setTheme(next)}
      aria-label={`Theme: ${theme ?? "system"}. Switch to ${next}.`}
      title={`Theme: ${theme ?? "system"}`}
    >
      {mounted ? <Icon className="h-4 w-4" /> : <span className="h-4 w-4" />}
    </Button>
  );
}
