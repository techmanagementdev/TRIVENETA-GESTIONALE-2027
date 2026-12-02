/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    './pages/**/*.{js,ts,jsx,tsx,mdx}',
    './components/**/*.{js,ts,jsx,tsx,mdx}',
    './app/**/*.{js,ts,jsx,tsx,mdx}',
  ],
  theme: {
    extend: {
      colors: {
        primary: {
          50: '#f0f4ff',
          100: '#e0e9ff',
          200: '#c7d7fe',
          300: '#a5b8fc',
          400: '#8b94f8',
          500: '#7c7cf0',  // Light purple-blue
          600: '#6b5ce6',
          700: '#5a4dd9',
          800: '#4a3fc7',
          900: '#3d33a8',
        },
        dark: {
          50: '#0f1419',  // Very dark blue-black (main background)
          100: '#1a1f2e', // Slightly lighter dark blue
          200: '#1e293b', // Card background
          300: '#334155', // Table headers, hover states
          400: '#475569', // Borders, inputs
          500: '#64748b', // Secondary text
          600: '#94a3b8', // Muted text
          700: '#cbd5e1', // Light text
          800: '#e2e8f0', // Very light text
          900: '#f1f5f9', // Almost white
        },
      },
      fontFamily: {
        sans: ['Inter', '-apple-system', 'BlinkMacSystemFont', 'Segoe UI', 'Roboto', 'sans-serif'],
      },
      boxShadow: {
        'sm': '0 1px 2px 0 rgb(0 0 0 / 0.05)',
        'DEFAULT': '0 1px 3px 0 rgb(0 0 0 / 0.1), 0 1px 2px -1px rgb(0 0 0 / 0.1)',
        'md': '0 4px 6px -1px rgb(0 0 0 / 0.1), 0 2px 4px -2px rgb(0 0 0 / 0.1)',
        'lg': '0 10px 15px -3px rgb(0 0 0 / 0.1), 0 4px 6px -4px rgb(0 0 0 / 0.1)',
      },
    },
  },
  plugins: [],
}




