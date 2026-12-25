from app.config import Settings


def test_outlook_uses_its_junk_folder():
    config = Settings(_env_file=None, EMAIL_PROVIDER="outlook")
    assert config.EMAIL_SYNC_FOLDERS == "INBOX,Junk Email"
