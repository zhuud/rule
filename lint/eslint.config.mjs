// style-js-ts.mdc、style-vue.mdc 的机械性规则由本配置强制。项目已有 ESLint 配置时以项目为准，可按需合并下列 rules。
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
      '@typescript-eslint/no-non-null-assertion': 'warn', // CODE-08
      '@typescript-eslint/no-floating-promises': 'error', // CODE-11
      '@typescript-eslint/use-unknown-in-catch-callback-variable': 'error', // CODE-12
      '@typescript-eslint/only-throw-error': 'error', // CODE-14
      '@typescript-eslint/consistent-type-imports': ['error', { fixStyle: 'inline-type-imports' }], // CODE-23
      '@typescript-eslint/ban-ts-comment': ['error', { 'ts-expect-error': 'allow-with-description' }], // BASE-05
    },
  },
  {
    linterOptions: { reportUnusedDisableDirectives: 'error' }, // BASE-05
    rules: {
      'no-var': 'error', // CODE-09
      'prefer-const': 'error', // CODE-09
      eqeqeq: ['error', 'always', { null: 'ignore' }], // CODE-10
      'no-eval': 'error', // CODE-13
      'no-implied-eval': 'error', // CODE-13
      'no-new-func': 'error', // CODE-13
      'no-extend-native': 'error', // CODE-13
      'no-duplicate-imports': 'error', // CODE-24
      'no-console': ['error', { allow: ['warn', 'error'] }], // STATE-10
      'vue/block-lang': ['error', { script: { lang: 'ts' } }], // VUE-01
      'vue/component-api-style': ['error', ['script-setup', 'composition']], // VUE-01
      'vue/block-order': ['error', { order: ['script', 'template', 'style'] }], // VUE-02
      'vue/no-import-compiler-macros': 'error', // VUE-04
      'vue/no-mutating-props': 'error', // VUE-06
      'vue/require-valid-default-prop': 'error', // VUE-07
      'vue/require-explicit-emits': 'error', // VUE-08、CODE-22
      'vue/no-setup-props-reactivity-loss': 'error', // VUE-15
      'vue/no-side-effects-in-computed-properties': 'error', // VUE-17
      'vue/no-async-in-computed-properties': 'error', // VUE-17
      'vue/require-v-for-key': 'error', // VUE-25
      'vue/no-use-v-if-with-v-for': 'error', // VUE-26
      'vue/multi-word-component-names': 'error', // CODE-20
      'vue/no-v-html': 'warn', // SAFE-01
      'vue/no-template-target-blank': 'error', // SAFE-03
    },
  },
)
