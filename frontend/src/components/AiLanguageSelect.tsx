import { tt } from '@/i18n'

/** Output languages offered for AI generation, as BCP-47 codes with their own-language names (so no translation is
 * needed). '' = write in the language of the material. The server accepts any valid BCP-47 code. */
export const AI_LANGUAGES: [string, string][] = [
  ['en', 'English'], ['he', 'עברית'], ['ar', 'العربية'], ['es', 'Español'], ['fr', 'Français'], ['de', 'Deutsch'],
  ['it', 'Italiano'], ['pt', 'Português'], ['ru', 'Русский'], ['uk', 'Українська'], ['tr', 'Türkçe'], ['nl', 'Nederlands'],
  ['pl', 'Polski'], ['hi', 'हिन्दी'], ['zh', '中文'], ['ja', '日本語'], ['ko', '한국어'],
]

export function AiLanguageSelect({ value, onChange, className = 'field' }: { value: string; onChange(v: string): void; className?: string }) {
  return (
    <select className={className} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">{tt("Same as the material")}</option>
      {AI_LANGUAGES.map(([code, name]) => <option key={code} value={code} lang={code}>{name}</option>)}
    </select>
  )
}

/** The request field: omit it to let the server follow the material's language. */
export const languageField = (v: string) => (v ? { language: v } : {})
