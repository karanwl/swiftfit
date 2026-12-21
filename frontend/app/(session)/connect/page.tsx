import type { Metadata } from "next";
import { ConnectGuide } from "@/components/connect/connect-guide";

export const metadata: Metadata = {
  title: "Connect SwiftFit to your assistant",
  description:
    "Add SwiftFit to your AI assistant as a custom connector.",
};

export default function ConnectPage() {
  return <ConnectGuide />;
}
