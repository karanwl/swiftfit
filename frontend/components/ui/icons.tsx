















interface IconProps {


  size?: number;
  className?: string;
}

function Svg({ size = 16, className, children }: IconProps & { children: React.ReactNode }) {
  return (
    <svg
      aria-hidden
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="square"
      strokeLinejoin="miter"
      className={className}
      // Optical alignment: a glyph sits on the text baseline, an SVG box does
      // not. Without this every icon rides a pixel high next to its label.
      style={{ display: "block", flexShrink: 0 }}
    >
      {children}
    </svg>
  );
}

export function CheckIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M20 6 9 17l-5-5" />
    </Svg>
  );
}

export function PlusIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M12 5v14M5 12h14" />
    </Svg>
  );
}

export function MinusIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M5 12h14" />
    </Svg>
  );
}

export function CloseIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M6 6l12 12M18 6L6 18" />
    </Svg>
  );
}

export function ChevronRightIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="m9 18 6-6-6-6" />
    </Svg>
  );
}

export function ChevronLeftIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="m15 18-6-6 6-6" />
    </Svg>
  );
}

export function ChevronDownIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="m6 9 6 6 6-6" />
    </Svg>
  );
}

export function ArrowUpIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M12 19V5m0 0-6 6m6-6 6 6" />
    </Svg>
  );
}

export function ArrowDownIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M12 5v14m0 0 6-6m-6 6-6-6" />
    </Svg>
  );
}

export function UploadIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M12 16V4m0 0L7 9m5-5 5 5" />
      <path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
    </Svg>
  );
}

export function DownloadIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M12 4v12m0 0 5-5m-5 5-5-5" />
      <path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
    </Svg>
  );
}



export function ExternalIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M9 5H5v14h14v-4M14 4h6v6M20 4l-8 8" />
    </Svg>
  );
}


export function RepeatIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M4 12a8 8 0 0 1 8-8c2.7 0 5 1.3 6.4 3.3M20 12a8 8 0 0 1-8 8c-2.7 0-5-1.3-6.4-3.3" />
      <path d="M19 4v4h-4M5 20v-4h4" />
    </Svg>
  );
}



export function RegisterIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M4 4h16v16H4z" />
      <path d="M8 4v16" />
      <path d="M11 9h6M11 13h6M11 17h3" />
    </Svg>
  );
}


export function FiledIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M4 7h7l2 2h7v10H4z" />
      <path d="M7 7V4h9v5" />
    </Svg>
  );
}


export function SheetPenIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M5 3h9l5 5v3" />
      <path d="M14 3v5h5" />
      <path d="M5 3v18h6" />
      <path d="M8 12h4M8 16h3" />
      <path d="m14 20 6-6 2 2-6 6h-2z" />
    </Svg>
  );
}



export function LeversIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M4 7h16M4 12h16M4 17h16" />
      <path d="M9 5v4M15 10v4M7 15v4" />
    </Svg>
  );
}


export function DialIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M3 18a9 9 0 0 1 18 0" />
      <path d="M3 18h3M18 18h3M12 9V6" />
      <path d="m12 18 4-5" />
    </Svg>
  );
}




export function GazetteerIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M4 4h16v16H4z" />
      <path d="M4 9h16M9 9v11" />
      <path d="M14.5 12a1.5 1.5 0 1 1 0 3 1.5 1.5 0 0 1 0-3z" />
    </Svg>
  );
}



export function ChatIcon(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M4 4h16v12H8l-4 4z" />
      <path d="M8 9h8M8 12h5" />
    </Svg>
  );
}
