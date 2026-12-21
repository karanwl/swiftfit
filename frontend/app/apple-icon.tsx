export const dynamic = "force-static";
import { ImageResponse } from "next/og";

// iOS reads `apple-touch-icon`, not the manifest, for the home-screen tile —
// and without one it uses a screenshot of the page. Same drawing as `icon.tsx`
// at the size Apple asks for.

export const size = { width: 180, height: 180 };
export const contentType = "image/png";

export default function AppleIcon() {
  return new ImageResponse(
    (
      <div
        style={{
          width: "100%",
          height: "100%",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          background: "#141c27",
          color: "#4fd8f0",
          fontSize: 83,
          fontWeight: 700,
          letterSpacing: -5,
          fontFamily: "ui-sans-serif, system-ui, -apple-system, Segoe UI, Helvetica, Arial, sans-serif",
        }}
      >
        SF
      </div>
    ),
    size,
  );
}
