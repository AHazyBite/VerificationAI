/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        brand: { 50: '#eef6f5', 100: '#cfe7e4', 200: '#a8d4d0', 300: '#7bbfbb', 400: '#4ca3a0', 500: '#1f766d', 600: '#1a6560', 700: '#145a53' },
      },
    },
  },
  plugins: [],
}
