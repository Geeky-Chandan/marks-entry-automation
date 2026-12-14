/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        ink: { DEFAULT: '#0F1B2D', 700: '#1B2A42', 500: '#3A4C68', 300: '#8894A6' },
        paper: '#F6F5F2',
        seal: { DEFAULT: '#1B4D3E', dark: '#143B30', light: '#E9F1ED' },
        // The gold of the university seal's ring, used only for the
        // letterhead register: masthead rule, notice strip, footer rule.
        gold: { DEFAULT: '#C9A227', light: '#FBF4DE', dark: '#9A7A15' },
        brass: { DEFAULT: '#A8842C', light: '#FBF3DF' },
        line: '#E4E2DB',
        ok: { DEFAULT: '#18794E', bg: '#E7F4EC' },
        warn: { DEFAULT: '#96520A', bg: '#FCF1E0' },
        bad: { DEFAULT: '#B42318', bg: '#FDEBE9' },
        info: { DEFAULT: '#1B4FBF', bg: '#EAF0FE' },
      },
      fontFamily: {
        sans: ['"IBM Plex Sans"', 'ui-sans-serif', 'system-ui', 'sans-serif'],
        // Reserved for the letterhead register: masthead and hero only.
        serif: ['"Source Serif 4"', 'Georgia', 'Cambria', 'serif'],
        mono: ['"IBM Plex Mono"', 'ui-monospace', 'SFMono-Regular', 'monospace'],
      },
      boxShadow: {
        card: '0 1px 2px rgba(15, 27, 45, 0.04), 0 1px 3px rgba(15, 27, 45, 0.06)',
        pop: '0 12px 32px rgba(15, 27, 45, 0.16)',
      },
      keyframes: {
        'fade-up': { '0%': { opacity: '0', transform: 'translateY(6px)' }, '100%': { opacity: '1', transform: 'none' } },
        'bar-pulse': { '0%,100%': { opacity: '1' }, '50%': { opacity: '.55' } },
        'row-in': { '0%': { opacity: '0', transform: 'translateY(4px)' }, '100%': { opacity: '1', transform: 'none' } },
      },
      animation: {
        'fade-up': 'fade-up .25s ease-out both',
        'bar-pulse': 'bar-pulse 1.4s ease-in-out infinite',
        'row-in': 'row-in .4s ease-out both',
      },
    },
  },
  plugins: [],
}
