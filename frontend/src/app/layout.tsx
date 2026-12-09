import type { Metadata } from "next";

import "./globals.css";

export const metadata: Metadata = {
  title: "Kiwoom Quant Desk | 주식 자동매매 대시보드",
  description: "키움증권 REST API 기반 국내 주식 자동매매 및 백테스팅 대시보드",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="ko">
      <body className="min-h-screen bg-slate-950 text-slate-100 antialiased">
        {children}
      </body>
    </html>
  );
}
