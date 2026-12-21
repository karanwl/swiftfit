export const dynamic = "force-static";
import { ImageResponse } from "next/og";

// THE APP ICON, DRAWN RATHER THAN SHIPPED. The site had no icon at all — no
// favicon, nothing for a home screen — and the manifest below needs a 192
// and a 512. Rendering them from the theme's own tokens means there is no
// PNG in the repo to drift from the palette, and Next also uses this for the
// tab favicon, which fixes that gap in the same file.
//
// Dark field, pen-blue mark: the same two tokens as the masthead in dark mode
// (`--color-field-2`, `--color-pen`). Chosen as the single look because a
// home-screen icon is not themed by the OS.

export const contentType = "image/png";

export function generateImageMetadata() {
  return [
    { id: "192", size: { width: 192, height: 192 }, contentType },
    { id: "512", size: { width: 512, height: 512 }, contentType },
  ];
}

export default async function Icon({ id }: { id: string | Promise<string> }) {
  // Next 16 hands route params over as a Promise; a sync read sees `{}` and
  // every size renders at the fallback.
  const size = Number(await id) || 512;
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
          fontSize: size * 0.46,
          fontWeight: 700,
          letterSpacing: size * -0.03,
          fontFamily: "ui-sans-serif, system-ui, -apple-system, Segoe UI, Helvetica, Arial, sans-serif",
        }}
      >
        SF
      </div>
    ),
    { width: size, height: size },
  );
}
