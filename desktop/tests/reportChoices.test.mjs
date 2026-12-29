import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readChoicePreference, saveChoicePreference } from '../src/reportChoices.ts';

test('讲评卷默认印人数，取消和全选都保留；禁用存储时仍能打开', () => {
  const values = new Map();
  const old = Object.getOwnPropertyDescriptor(globalThis,'localStorage');
  try {
    Object.defineProperty(globalThis,'localStorage',{configurable:true,
      value:{getItem:k=>values.get(k),setItem:(k,v)=>values.set(k,v)}});
    assert.equal(readChoicePreference(),true);
    saveChoicePreference(false);
    assert.equal(readChoicePreference(),false);
    saveChoicePreference(true);
    assert.equal(readChoicePreference(),true);
    Object.defineProperty(globalThis,'localStorage',{configurable:true,get(){throw new Error('denied')}});
    assert.equal(readChoicePreference(),true);
    saveChoicePreference(false);
  } finally {
    if (old) Object.defineProperty(globalThis,'localStorage',old);
    else delete globalThis.localStorage;
  }
});
