BEGIN IMMEDIATE;
ALTER TABLE items ADD COLUMN ai_status TEXT NOT NULL DEFAULT 'none' CHECK(ai_status IN ('none','pending','ready','failed'));
ALTER TABLE items ADD COLUMN ai_text TEXT NOT NULL DEFAULT '';
CREATE INDEX items_recognition ON items(id) WHERE ai_status='pending';
DROP TRIGGER item_insert;
DROP TRIGGER item_edit;
DROP TRIGGER item_delete;
DROP TABLE search;
CREATE VIRTUAL TABLE search USING fts5(code,title,body,tags,url,filename,ai_text,tokenize='trigram');
INSERT INTO search(rowid,code,title,body,tags,url,filename,ai_text) SELECT id,code,title,body,tags,url,filename,ai_text FROM items;
CREATE TRIGGER item_insert AFTER INSERT ON items BEGIN
  INSERT INTO search(rowid,code,title,body,tags,url,filename,ai_text) VALUES(new.id,new.code,new.title,new.body,new.tags,new.url,new.filename,new.ai_text);
END;
CREATE TRIGGER item_edit AFTER UPDATE OF title,body,tags,url,ai_text ON items BEGIN
  UPDATE search SET title=new.title,body=new.body,tags=new.tags,url=new.url,ai_text=new.ai_text WHERE rowid=new.id;
END;
CREATE TRIGGER item_delete AFTER DELETE ON items BEGIN
  DELETE FROM search WHERE rowid=old.id;
END;
PRAGMA user_version = 2;
COMMIT;
