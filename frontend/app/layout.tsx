import type { Metadata, Viewport } from "next";
import { Schibsted_Grotesk, Spline_Sans_Mono } from "next/font/google";
import "./globals.css";














const schibsted = Schibsted_Grotesk({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-schibsted",
  display: "swap",
});

const splineMono = Spline_Sans_Mono({
  subsets: ["latin"],
  variable: "--font-spline-mono",
  display: "swap",
});

export const metadata: Metadata = {
  title: "SwiftFit",
  description:
    "Tailored resumes, in your AI assistant. Share a job link and SwiftFit writes a one-page resume for it from your own history, then tracks the application.",

















};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: [
    { color: "#f6f5f2" },
  ],
};















const THEME_INIT = `
(function () {
  try {
    var t = localStorage.getItem("nexa-theme");
    if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
  } catch (e) {}
})();
`;






















export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html
      lang="en"
      className={`${schibsted.variable} ${splineMono.variable}`}
      // The inline script stamps `data-theme` before React hydrates, so the
      // server's markup and the client's disagree by design on that attribute.
      suppressHydrationWarning
    >
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT }} />
      </head>
      <body className="min-h-screen bg-stock text-ink antialiased">
        {children}
      </body>
    </html>
  );
}
