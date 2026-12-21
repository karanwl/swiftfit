export const dynamic = "force-static";
import type { MetadataRoute } from "next";

// Lets a browser install SwiftFit as a standalone window.

export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "SwiftFit",
    short_name: "SwiftFit",
    description:
      "Tailored resumes written from your own history, on your own computer.",
    start_url: "/applications",
    scope: "/",
    display: "standalone",
    background_color: "#141c27",
    theme_color: "#141c27",
    icons: [
      { src: "/icon/192", sizes: "192x192", type: "image/png", purpose: "any" },
      { src: "/icon/512", sizes: "512x512", type: "image/png", purpose: "any" },
    ],
  };
}
