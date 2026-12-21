

















import type {
  InputHTMLAttributes,
  ReactNode,
  SelectHTMLAttributes,
  TextareaHTMLAttributes,
} from "react";

function cx(...parts: Array<string | false | null | undefined>) {
  return parts.filter(Boolean).join(" ");
}

const CONTROL =
  "w-full rounded-m border border-rule-strong bg-field-2 px-3 text-body text-ink " +
  "transition-colors duration-(--duration-fast) ease-(--ease-out-quart) " +
  "placeholder:text-ink-4 hover:border-ink-3 " +
  "aria-invalid:border-stamp " +
  "disabled:cursor-not-allowed disabled:opacity-45";

function Label({
  label,
  hint,
  error,
  children,
}: {
  label: string;
  hint?: ReactNode;
  error?: string;
  children: ReactNode;
}) {
  return (
    <label className="block">
      <span className="caption">{label}</span>
      <span className="mt-1 block">{children}</span>
      {/* Hint before error, and the error replaces nothing — the user needs the
          rule and the failure at once to correct the input. */}
      {hint && !error && <span className="mt-1 block text-meta text-ink-3">{hint}</span>}
      {error && <span className="mt-1 block text-meta text-stamp">{error}</span>}
    </label>
  );
}

export function Field({
  label,
  hint,
  error,
  className,
  ...rest
}: InputHTMLAttributes<HTMLInputElement> & {
  label: string;
  hint?: ReactNode;
  error?: string;
}) {
  return (
    <Label label={label} hint={hint} error={error}>
      <input
        aria-invalid={error ? true : undefined}
        className={cx(CONTROL, "h-10", className)}
        {...rest}
      />
    </Label>
  );
}

export function TextareaField({
  label,
  hint,
  error,
  className,
  ...rest
}: TextareaHTMLAttributes<HTMLTextAreaElement> & {
  label: string;
  hint?: ReactNode;
  error?: string;
}) {
  return (
    <Label label={label} hint={hint} error={error}>
      <textarea
        aria-invalid={error ? true : undefined}
        className={cx(CONTROL, "py-2 leading-relaxed", className)}
        {...rest}
      />
    </Label>
  );
}

export function SelectField({
  label,
  hint,
  error,
  className,
  children,
  ...rest
}: SelectHTMLAttributes<HTMLSelectElement> & {
  label: string;
  hint?: ReactNode;
  error?: string;
}) {
  return (
    <Label label={label} hint={hint} error={error}>
      <select
        aria-invalid={error ? true : undefined}
        className={cx(CONTROL, "h-10", className)}
        {...rest}
      >
        {children}
      </select>
    </Label>
  );
}




export const controlClass = CONTROL;
