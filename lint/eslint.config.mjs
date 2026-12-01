// JS/TS、Vue 和 Web 安全规则的〔lint〕标记对应下列检查。已有项目按需合并到其 ESLint 配置。
// 依赖：eslint、@eslint/js、typescript-eslint、eslint-plugin-vue（9.32 及以上）。
import js from '@eslint/js'
import pluginVue from 'eslint-plugin-vue'
import tseslint from 'typescript-eslint'

export default tseslint.config(
  { ignores: ['dist/**', 'coverage/**', '**/*.d.ts'] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  ...pluginVue.configs['flat/essential'], // 排版交给 Prettier，不用含格式规则的 recommended
  {
    files: ['**/*.{ts,tsx,vue}'],
    languageOptions: {
      parserOptions: {
        parser: tseslint.parser,
        projectService: true,
        extraFileExtensions: ['.vue'],
      },
    },
    rules: {
      '@typescript-eslint/no-explicit-any': 'error', // CODE-02
      '@typescript-eslint/no-non-null-assertion': 'warn', // CODE-06
      '@typescript-eslint/no-floating-promises': 'error', // CODE-09
      '@typescript-eslint/use-unknown-in-catch-callback-variable': 'error', // CODE-10
      '@typescript-eslint/only-throw-error': 'error', // CODE-12
      '@typescript-eslint/consistent-type-imports': ['error', { fixStyle: 'inline-type-imports' }], // CODE-15
      '@typescript-eslint/ban-ts-comment': ['error', { 'ts-expect-error': 'allow-with-description' }], // BASE-02
    },
  },
  {
    linterOptions: { reportUnusedDisableDirectives: 'error' }, // BASE-02
    rules: {
      'no-var': 'error', // CODE-07
      'prefer-const': 'error', // CODE-07
      eqeqeq: ['error', 'always', { null: 'ignore' }], // CODE-08
      'no-eval': 'error', // CODE-11
      'no-implied-eval': 'error', // CODE-11
      'no-new-func': 'error', // CODE-11
      'no-extend-native': 'error', // CODE-11
      'no-duplicate-imports': 'error', // CODE-16
      'no-console': ['error', { allow: ['warn', 'error'] }], // STATE-01
      'vue/block-lang': ['error', { script: { lang: 'ts' } }], // VUE-01
      'vue/component-api-style': ['error', ['script-setup', 'composition']], // VUE-01
      'vue/block-order': ['error', { order: ['script', 'template', 'style'] }], // VUE-02
      'vue/no-import-compiler-macros': 'error', // VUE-04
      'vue/no-mutating-props': 'error', // VUE-05
      'vue/require-valid-default-prop': 'error', // VUE-06
      'vue/require-explicit-emits': 'error', // VUE-07
      'vue/no-setup-props-reactivity-loss': 'error', // VUE-13
      'vue/no-side-effects-in-computed-properties': 'error', // VUE-15
      'vue/no-async-in-computed-properties': 'error', // VUE-15
      'vue/require-v-for-key': 'error', // VUE-18
      'vue/no-use-v-if-with-v-for': 'error', // VUE-19
      'vue/multi-word-component-names': 'error', // CODE-20
      'vue/no-v-html': 'warn', // SAFE-01
      'vue/no-template-target-blank': 'error', // SAFE-03
    },
  },
)
