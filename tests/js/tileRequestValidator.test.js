const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const validatorPath = path.join(__dirname, '..', '..', 'tileRequestValidator.js');
const source = fs.readFileSync(validatorPath, 'utf8');
const context = { console: { log() {} } };
vm.createContext(context);
vm.runInContext(source, context, { filename: 'tileRequestValidator.js' });

function invoke(uri) {
    return context.handler({ request: { uri: uri } });
}

function jsonBody(response) {
    return JSON.parse(response.body);
}

test('redirects grid method root paths to the site root', () => {
    for (const uri of ['/min', '/min/', '/max/', '/idw', '/count/']) {
        const response = invoke(uri);
        assert.equal(response.statusCode, 302);
        assert.equal(response.headers.location.value, '/');
    }
});

test('rejects unknown grid methods', () => {
    const response = invoke('/elevation/18/77154/98583.jpg');
    assert.equal(response.statusCode, 404);
    assert.match(jsonBody(response).message, /Invalid grid method/);
});

test('rejects non-integer zoom values', () => {
    for (const uri of ['/min/18.5/77154/98583.jpg', '/min/abc/77154/98583.jpg']) {
        const response = invoke(uri);
        assert.equal(response.statusCode, 404);
        assert.match(jsonBody(response).message, /Zoom level must be an integer/);
    }
});

test('rejects unsupported zoom levels', () => {
    for (const uri of ['/min/13/1542/1971.jpg', '/min/20/1234453/1577446.jpg']) {
        const response = invoke(uri);
        assert.equal(response.statusCode, 404);
        assert.match(jsonBody(response).message, /Unsupported zoom level/);
    }
});

test('rejects incomplete paths and non-jpg extensions', () => {
    for (const uri of [
        '/min/18/1',
        '/min/18/77154/98583',
        '/min/18/77154/98583.png',
    ]) {
        const response = invoke(uri);
        assert.equal(response.statusCode, 404);
    }
});

test('rejects non-integer tile coordinates', () => {
    for (const uri of [
        '/min/18/abc/98583.jpg',
        '/min/18/77154/def.jpg',
        '/min/18/-1/98583.jpg',
    ]) {
        const response = invoke(uri);
        assert.equal(response.statusCode, 404);
        assert.match(jsonBody(response).message, /non-negative integers/);
    }
});

test('redirects tiles outside 3DEP coverage to the no-data tile', () => {
    const response = invoke('/min/18/131072/87176.jpg');
    assert.equal(response.statusCode, 302);
    assert.equal(response.headers.location.value, '/no_data.jpg');
});

test('passes covered tile requests through unchanged', () => {
    const request = { uri: '/min/18/77154/98583.jpg' };
    const response = context.handler({ request: request });
    assert.equal(response, request);
});
