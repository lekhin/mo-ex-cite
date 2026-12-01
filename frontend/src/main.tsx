import React, { useState } from "react";
import ReactDOM from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import "./index.css";
import Layout from "./Layout";
import Dashboard from "./pages/Dashboard";
import Optimize from "./pages/Optimize";
import Tax from "./pages/Tax";
import IndexPage from "./pages/Index";
import Calendar from "./pages/Calendar";
import Bonds from "./pages/Bonds";
import Analytics from "./pages/Analytics";
import Iis from "./pages/Iis";

const qc = new QueryClient({ defaultOptions: { queries: {
  refetchOnWindowFocus: false,
  // данные меняются раз в день (снапшоты/веса); рефетч только при монтировании
  // чаще раза в минуту не нужен — иначе каждый переход между страницами дёргает API
  staleTime: 60_000,
} } });

function Root() {
  const [accountId, setAccountId] = useState<number | null>(null);
  return (
    <BrowserRouter>
      <Routes>
        <Route element={<Layout accountId={accountId} setAccountId={setAccountId} />}>
          <Route index element={<Dashboard />} />
          <Route path="optimize" element={<Optimize />} />
          <Route path="tax" element={<Tax />} />
          <Route path="index" element={<IndexPage />} />
          <Route path="calendar" element={<Calendar />} />
          <Route path="bonds" element={<Bonds />} />
          <Route path="analytics" element={<Analytics />} />
          <Route path="iis" element={<Iis />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <QueryClientProvider client={qc}>
      <Root />
    </QueryClientProvider>
  </React.StrictMode>,
);
