import { readFile } from 'node:fs/promises';
import Ajv2020 from 'ajv/dist/2020.js';
import addFormats from 'ajv-formats';

const load = async (name) => JSON.parse(await readFile(new URL('../../schema/' + name, import.meta.url), 'utf8'));

export const ajv = new Ajv2020({ allErrors: true, strict: false });
addFormats(ajv);
ajv.addSchema(await load('normalized-item.schema.json'));
ajv.addSchema(await load('work-item.schema.json'));

const compiled = {
  normalizedItem: ajv.getSchema('https://task-flow.dsh.local/schema/normalized-item.schema.json'),
  workItem: ajv.getSchema('https://task-flow.dsh.local/schema/work-item.schema.json'),
};

export class SchemaError extends Error {
  constructor(schema, errors) {
    super(schema + ' invalid: ' + ajv.errorsText(errors));
    this.schema = schema;
    this.errors = errors;
  }
}

function check(name, value) {
  const validate = compiled[name];
  if (!validate(value)) throw new SchemaError(name, validate.errors);
  return value;
}

export const assertNormalizedItem = (value) => check('normalizedItem', value);
export const assertWorkItem = (value) => check('workItem', value);
