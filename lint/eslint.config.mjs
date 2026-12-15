// JS/TS、Vue 和 Web 安全规则的〔lint〕标记对应下列检查。已有项目按需合并到其 ESLint 配置。
// 依赖：eslint、@eslint/js、typescript、typescript-eslint 8、eslint-plugin-vue（9.32 及以上）。
// TS 和 Vue 文件须由项目 tsconfig.json 覆盖；纯 JS 文件不需要类型服务。
import js from '@eslint/js'
import pluginVue from 'eslint-plugin-vue'
import tseslint from 'typescript-eslint'

export default tseslint.config(
  { ignores: ['dist/**', 'coverage/**', '**/*.d.{ts,mts,cts}'] },
  js.configs.recommended,
  {
    files: ['**/*.{js,jsx,mjs,cjs}'],
    plugins: { '@typescript-eslint': tseslint.plugin },
    languageOptions: {
      globals: { console: 'readonly' },
      parserOptions: { ecmaFeatures: { jsx: true } },
    },
  },
  {
    files: ['**/*.cjs'],
    languageOptions: {
      globals: {
        module: 'readonly',
        exports: 'writable',
        require: 'readonly',
        __dirname: 'readonly',
        __filename: 'readonly',
      },
    },
  },
  {
    files: ['**/*.{ts,tsx,mts,cts,vue}'],
    extends: tseslint.configs.recommended,
    languageOptions: {
      parserOptions: {
        parser: tseslint.parser,
        projectService: true,
        tsconfigRootDir: import.meta.dirname,
        extraFileExtensions: ['.vue'],
      },
    },
    rules: {
      '@typescript-eslint/no-explicit-any': 'error', // CODE-02
      '@typescript-eslint/no-non-null-assertion': 'warn', // CODE-05
      '@typescript-eslint/no-floating-promises': ['error', { ignoreVoid: false }], // CODE-11
      '@typescript-eslint/use-unknown-in-catch-callback-variable': 'error', // CODE-12
      '@typescript-eslint/only-throw-error': 'error',
      '@typescript-eslint/consistent-type-imports': ['error', { fixStyle: 'inline-type-imports' }], // CODE-16
      '@typescript-eslint/no-import-type-side-effects': 'error', // CODE-16
    },
  },
  ...pluginVue.configs['flat/essential'], // 排版交给 Prettier，不用含格式规则的 recommended
  {
    linterOptions: { reportUnusedDisableDirectives: 'error' }, // BASE-02
    rules: {
      '@typescript-eslint/ban-ts-comment': ['error', { 'ts-expect-error': 'allow-with-description' }], // BASE-02
      'no-var': 'error',
      'prefer-const': 'error',
      eqeqeq: ['error', 'always', { null: 'ignore' }],
      'no-eval': 'error',
      'no-implied-eval': 'error',
      'no-new-func': 'error',
      'no-extend-native': 'error',
      'no-duplicate-imports': 'error',
      'no-console': ['error', { allow: ['warn', 'error'] }], // CODE-14
      'vue/block-lang': ['error', { script: { lang: 'ts' } }], // VUE-01
      'vue/component-api-style': ['error', ['script-setup', 'composition']], // VUE-01
      'vue/block-order': ['error', { order: ['script', 'template', 'style'] }], // VUE-02
      ...(pluginVue.rules['no-import-compiler-macros'] && {
        'vue/no-import-compiler-macros': 'error',
      }),
      'vue/no-mutating-props': 'error', // VUE-04
      'vue/require-valid-default-prop': 'error', // VUE-05
      'vue/require-explicit-emits': 'error', // VUE-06
      'vue/no-setup-props-reactivity-loss': 'error', // VUE-13
      'vue/no-side-effects-in-computed-properties': 'error', // VUE-17
      'vue/no-async-in-computed-properties': 'error', // VUE-17
      'vue/require-v-for-key': 'error', // VUE-19
      'vue/no-use-v-if-with-v-for': 'error',
      'vue/multi-word-component-names': 'error',
      'vue/no-v-html': 'warn', // SAFE-01
      'vue/no-template-target-blank': 'error', // SAFE-03
    },
  },
)
