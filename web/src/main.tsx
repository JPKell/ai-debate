import { SessionProvider } from "@jpkell/auth-client";
import { configureStyleNonce, ThemeProvider, ToastProvider, TooltipProvider } from "@jpkell/ui";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./main.css";

configureStyleNonce();

const queries = new QueryClient({
  defaultOptions: {
    queries: {
      retry: (n, e) =>
        n < 3 && (e as { isWaiting?: boolean }).isWaiting === true,
    },
  },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ThemeProvider app="ai-debate" defaultDensity="comfortable">
      <SessionProvider>
        <QueryClientProvider client={queries}>
          <TooltipProvider>
            <ToastProvider>
              <App />
            </ToastProvider>
          </TooltipProvider>
        </QueryClientProvider>
      </SessionProvider>
    </ThemeProvider>
  </StrictMode>,
);
