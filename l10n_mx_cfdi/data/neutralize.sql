-- A neutralized database, such as a copy of production, must not stamp,
-- cancel nor query real CFDI: send every PAC service to its test environment.
-- The credentials and certificates stay, ready for tests.
UPDATE l10n_mx_cfdi_cfdi_service
   SET sandbox_mode = true;
