/* Web Worker: incremental SHA-256 of a File off the main thread. */
'use strict';

importScripts('/static/sha256.js');

var CHUNK = 512 * 1024;

self.onmessage = async function (ev) {
  var msg = ev.data || {};
  if (msg.type !== 'hash') {
    return;
  }
  var id = msg.id;
  var file = msg.file;
  try {
    if (!file) {
      throw new Error('No file provided.');
    }
    var hasher = new Sha256();
    var total = file.size || 0;
    var lastReported = -Infinity;
    function report(done) {
      if (done - lastReported < CHUNK && done < total) {
        return;
      }
      lastReported = done;
      self.postMessage({ id: id, progress: done, total: total });
    }
    if (file.stream) {
      var reader = file.stream().getReader();
      while (true) {
        var r = await reader.read();
        if (r.done) {
          break;
        }
        hasher.update(r.value);
        report(hasher.total);
      }
    } else {
      for (var off = 0; off < total; off += CHUNK) {
        var ab = await file.slice(off, Math.min(total, off + CHUNK)).arrayBuffer();
        hasher.update(new Uint8Array(ab));
        report(Math.min(total, off + CHUNK));
      }
    }
    self.postMessage({ id: id, sha256: hasher.hex() });
  } catch (e) {
    self.postMessage({ id: id, error: (e && e.message) || 'Hashing failed.' });
  }
};
