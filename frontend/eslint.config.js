import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import { defineConfig, globalIgnores } from 'eslint/config'

export default defineConfig([
  globalIgnores(['dist', 'public/design-preview', 'public/design-preview-*']),
  {
    files: ['**/*.{js,jsx}'],
    extends: [
      js.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
      parserOptions: {
        ecmaVersion: 'latest',
        ecmaFeatures: { jsx: true },
        sourceType: 'module',
      },
    },
    rules: {
      'no-empty': ['error', { allowEmptyCatch: true }],
      'no-unused-vars': ['error', {
        argsIgnorePattern: '^_',
        caughtErrorsIgnorePattern: '^(_|e|err)$',
        varsIgnorePattern: '^[A-Z_]',
      }],
      'react-hooks/immutability': 'off',
      'react-hooks/preserve-manual-memoization': 'off',
      'react-hooks/purity': 'off',
      'react-hooks/set-state-in-effect': 'off',
      'react-hooks/use-memo': 'off',
      'react-refresh/only-export-components': 'warn',
    },
  },
  {
    files: [
      'src/__tests__/featherFallBrowserSmoke.test.js',
      'src/__tests__/stage7EvidenceVerifier.test.js',
      'src/__tests__/stage7PostdeployHealthcheck.test.js',
      'src/__tests__/stage8ComprehensiveGate.test.js',
    ],
    languageOptions: {
      globals: globals.node,
    },
  },
])
