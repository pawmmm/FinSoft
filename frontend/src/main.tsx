import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import App from "./App";
import { Gate } from "./session/Gate";
import { SetupGate } from "./setup/SetupGate";
import "./style.css";

const client = new QueryClient({
  defaultOptions: {
    queries: { staleTime: 60_000, retry: 1, refetchOnWindowFocus: false },
  },
});
ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <QueryClientProvider client={client}>
      <BrowserRouter>
        <Gate>
          <SetupGate>
            <App />
          </SetupGate>
        </Gate>
      </BrowserRouter>
    </QueryClientProvider>
  </React.StrictMode>,
);
