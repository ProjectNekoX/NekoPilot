package adminclient

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

type ObservedIPRecord struct {
	IP            string   `json:"ip"`
	IsLocal       bool     `json:"is_local"`
	LocalKind     string   `json:"local_kind"`
	Subnet        string   `json:"subnet"`
	Hits          int      `json:"hits"`
	LastSeenAt    float64  `json:"last_seen_at"`
	Clients       []string `json:"clients"`
	Authenticated bool     `json:"authenticated"`
}

type ObservedClientSummary struct {
	ClientID      string  `json:"client_id"`
	Label         string  `json:"label"`
	Hits          int     `json:"hits"`
	UniqueIPs     int     `json:"unique_ips"`
	LastSeenAt    float64 `json:"last_seen_at"`
	Authenticated bool    `json:"authenticated"`
	HasLocalIP    bool    `json:"has_local_ip"`
}

type ObservedPublicURL struct {
	URL                   string                  `json:"url"`
	Host                  string                  `json:"host"`
	Source                string                  `json:"source"`
	FirstSeenAt           float64                 `json:"first_seen_at"`
	LastSeenAt            float64                 `json:"last_seen_at"`
	Hits                  int                     `json:"hits"`
	LastClientIP          string                  `json:"last_client_ip"`
	LastClientIPIsLocal   bool                    `json:"last_client_ip_is_local"`
	LastClientIPLocalKind string                  `json:"last_client_ip_local_kind"`
	RecentIPs             []string                `json:"recent_ips"`
	IPRecords             []ObservedIPRecord      `json:"ip_records"`
	ClientSummaries       []ObservedClientSummary `json:"client_summaries"`
	HasLocalIP            bool                    `json:"has_local_ip"`
	UnauthenticatedHits   int                     `json:"unauthenticated_hits"`
}

type HealthSnapshot struct {
	Status              string              `json:"status"`
	LockedDown          bool                `json:"locked_down"`
	LockdownReason      string              `json:"lockdown_reason"`
	UptimeSec           float64             `json:"uptime_sec"`
	Host                string              `json:"host"`
	Port                int                 `json:"port"`
	AdminPort           int                 `json:"admin_port"`
	ActiveRequests      int                 `json:"active_requests"`
	TotalAllowed        int                 `json:"total_allowed"`
	TotalDenied         int                 `json:"total_denied"`
	EnabledModules      []string            `json:"enabled_modules"`
	ManagedProcessCount int                 `json:"managed_process_count"`
	OAuthEnabled        bool                `json:"oauth_enabled"`
	TurboMode           bool                `json:"turbo_mode"`
	IsAdmin             bool                `json:"is_admin"`
	ConfigPath          string              `json:"config_path"`
	ObservedPublicURLs  []ObservedPublicURL `json:"observed_public_urls"`
}

type AuditEvent struct {
	ID         string                 `json:"id"`
	Timestamp  string                 `json:"timestamp"`
	ClientID   string                 `json:"client_id"`
	Module     string                 `json:"module"`
	Tool       string                 `json:"tool"`
	Args       map[string]interface{} `json:"args"`
	Decision   string                 `json:"decision"`
	Status     string                 `json:"status"`
	DurationMs float64                `json:"duration_ms"`
	Message    string                 `json:"message"`
}

type AuditDateEntry struct {
	Date      string `json:"date"`
	Filename  string `json:"filename"`
	Count     int    `json:"count"`
	SizeBytes int64  `json:"size_bytes"`
	IsToday   bool   `json:"is_today"`
	IsLegacy  bool   `json:"is_legacy"`
}

type AuditDatesResponse struct {
	Today string           `json:"today"`
	Dates []AuditDateEntry `json:"dates"`
}

type DiffLine struct {
	Type    string `json:"type"`
	OldLine *int   `json:"old_line"`
	NewLine *int   `json:"new_line"`
	Text    string `json:"text"`
}

type FileChangeRecord struct {
	ID                string `json:"id"`
	Timestamp         string `json:"timestamp"`
	ClientID          string `json:"client_id"`
	Tool              string `json:"tool"`
	Action            string `json:"action"`
	Path              string `json:"path"`
	AbsPath           string `json:"abs_path"`
	DstPath           string `json:"dst_path"`
	DstAbsPath        string `json:"dst_abs_path"`
	TrashPath         string `json:"trash_path"`
	BeforeExisted     bool   `json:"before_existed"`
	IsBinary          bool   `json:"is_binary"`
	SnapshotTruncated bool   `json:"snapshot_truncated"`
	LinesAdded        int    `json:"lines_added"`
	LinesRemoved      int    `json:"lines_removed"`
	Summary           string `json:"summary"`
	RolledBack        bool   `json:"rolled_back"`
	RolledBackAt      string `json:"rolled_back_at"`
	Reviewed          bool   `json:"reviewed"`
	ReviewedAt        string `json:"reviewed_at"`
	CanRollback       bool   `json:"can_rollback"`
}

type ImageDiffItem struct {
	Path          string `json:"path"`
	Status        string `json:"status"`
	Mime          string `json:"mime"`
	BeforeDataURL string `json:"before_data_url,omitempty"`
	AfterDataURL  string `json:"after_data_url,omitempty"`
	BeforeSize    int    `json:"before_size"`
	AfterSize     int    `json:"after_size"`
	BeforeWidth   int    `json:"before_width,omitempty"`
	BeforeHeight  int    `json:"before_height,omitempty"`
	AfterWidth    int    `json:"after_width,omitempty"`
	AfterHeight   int    `json:"after_height,omitempty"`
	Note          string `json:"note,omitempty"`
}

type FileChangeDiff struct {
	FileChangeRecord
	Lines     []DiffLine      `json:"lines"`
	Images    []ImageDiffItem `json:"images,omitempty"`
	Truncated bool            `json:"truncated"`
	Note      string          `json:"note"`
}

type RollbackResult struct {
	RolledBack bool             `json:"rolled_back"`
	Detail     string           `json:"detail"`
	Record     FileChangeRecord `json:"record"`
}

type ReviewResult struct {
	Reviewed bool             `json:"reviewed"`
	Detail   string           `json:"detail"`
	Record   FileChangeRecord `json:"record"`
}

type ReviewAllResult struct {
	ReviewedCount int    `json:"reviewed_count"`
	Detail        string `json:"detail"`
}

type TrashItem struct {
	Name         string `json:"name"`
	TrashPath    string `json:"trash_path"`
	OriginalPath string `json:"original_path"`
	Source       string `json:"source"`
	DeletedAt    string `json:"deleted_at"`
	SizeBytes    int64  `json:"size_bytes"`
	IsDir        bool   `json:"is_dir"`
	CanRestore   bool   `json:"can_restore"`
}

type TrashRestoreResult struct {
	Restored     bool   `json:"restored"`
	OriginalPath string `json:"original_path"`
	TrashPath    string `json:"trash_path"`
}

type TrashDeleteResult struct {
	Deleted    bool   `json:"deleted"`
	TrashPath  string `json:"trash_path"`
	FreedBytes int64  `json:"freed_bytes"`
}

type TrashEmptyResult struct {
	Emptied      bool  `json:"emptied"`
	RemovedItems int   `json:"removed_items"`
	FreedBytes   int64 `json:"freed_bytes"`
	SkippedItems int   `json:"skipped_items"`
}

type DiscoveredWindow struct {
	WindowID    int    `json:"window_id"`
	Title       string `json:"title"`
	ProcessName string `json:"process_name"`
	PID         int    `json:"pid"`
	Width       int    `json:"width"`
	Height      int    `json:"height"`
}

type OAuthSession struct {
	TokenID        string   `json:"token_id"`
	ClientID       string   `json:"client_id"`
	ClientName     string   `json:"client_name"`
	AllowedModules []string `json:"allowed_modules"`
	IssuedAt       float64  `json:"issued_at"`
	ExpiresAt      float64  `json:"expires_at"`
	Active         bool     `json:"active"`
	DeviceKey      string   `json:"device_key"`
	DeviceID       string   `json:"device_id"`
	DeviceLabel    string   `json:"device_label"`
	DeviceAlias    string   `json:"device_alias"`
	DeviceRemoteIP string   `json:"device_remote_ip"`
}

type OAuthState struct {
	Enabled                     bool           `json:"enabled"`
	AllowDynamicRegistration    bool           `json:"allow_dynamic_registration"`
	ApprovalPasscode            string         `json:"approval_passcode"`
	PasscodeRefreshIntervalSec  int            `json:"passcode_refresh_interval_sec"`
	PasscodeExpiresInSec        int            `json:"passcode_expires_in_sec"`
	PasscodeLockoutRemainingSec int            `json:"passcode_lockout_remaining_sec"`
	StaticClientID              string         `json:"static_client_id"`
	HasStaticSecret             bool           `json:"has_static_secret"`
	RegisteredClientCount       int            `json:"registered_client_count"`
	Sessions                    []OAuthSession `json:"sessions"`
}

type PendingApproval struct {
	ApprovalID       string   `json:"approval_id"`
	DeviceKey        string   `json:"device_key"`
	Label            string   `json:"label"`
	AuthType         string   `json:"auth_type"`
	ClientName       string   `json:"client_name"`
	RemoteIP         string   `json:"remote_ip"`
	UserAgent        string   `json:"user_agent"`
	RedirectURI      string   `json:"redirect_uri"`
	MachineID        string   `json:"machine_id"`
	MachineIDSource  string   `json:"machine_id_source"`
	RequestedModules []string `json:"requested_modules"`
	CreatedAt        float64  `json:"created_at"`
	ExpiresAt        float64  `json:"expires_at"`
	Status           string   `json:"status"`
}

type TrustedDevice struct {
	DeviceKey       string   `json:"device_key"`
	Label           string   `json:"label"`
	AuthType        string   `json:"auth_type"`
	ClientName      string   `json:"client_name"`
	RemoteIP        string   `json:"remote_ip"`
	UserAgent       string   `json:"user_agent"`
	RedirectHost    string   `json:"redirect_host"`
	MachineID       string   `json:"machine_id"`
	MachineIDSource string   `json:"machine_id_source"`
	Alias           string   `json:"alias"`
	Clients         []string `json:"clients"`
	ApprovedAt      float64  `json:"approved_at"`
	LastSeenAt      float64  `json:"last_seen_at"`
}

type DeviceTrustState struct {
	Enabled            bool              `json:"enabled"`
	ApprovalTimeoutSec int               `json:"approval_timeout_sec"`
	Pending            []PendingApproval `json:"pending"`
	Trusted            []TrustedDevice   `json:"trusted"`
}

type DeviceApprovalEvent struct {
	Action    string           `json:"action"`
	Approval  *PendingApproval `json:"approval,omitempty"`
	DeviceKey string           `json:"device_key,omitempty"`
}

type Client struct {
	baseURL    string
	secret     string
	httpClient *http.Client
}

func New(adminHost string, adminPort int, secret string) *Client {
	if adminHost == "" {
		adminHost = "127.0.0.1"
	}
	return &Client{
		baseURL: fmt.Sprintf("http://%s:%d", adminHost, adminPort),
		secret:  secret,
		httpClient: &http.Client{
			// Per-call deadlines are enforced by ctx in app.go (2s..25s); keep client timeout above max ctx timeout.
			Timeout: 35 * time.Second,
		},
	}
}

func (c *Client) doJSON(ctx context.Context, method, path string, body interface{}, out interface{}) error {
	var reader io.Reader
	if body != nil {
		raw, err := json.Marshal(body)
		if err != nil {
			return err
		}
		reader = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.baseURL+path, reader)
	if err != nil {
		return err
	}
	req.Header.Set("X-Admin-Secret", c.secret)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := c.httpClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 300 {
		msg, _ := io.ReadAll(resp.Body)
		return fmt.Errorf("admin api %s %s failed (%d): %s", method, path, resp.StatusCode, string(msg))
	}
	if out != nil {
		return json.NewDecoder(resp.Body).Decode(out)
	}
	return nil
}

func (c *Client) Health(ctx context.Context) (HealthSnapshot, error) {
	var snap HealthSnapshot
	err := c.doJSON(ctx, http.MethodGet, "/admin/health", nil, &snap)
	return snap, err
}

func (c *Client) TriggerPanic(ctx context.Context, reason string) error {
	return c.doJSON(ctx, http.MethodPost, "/admin/panic", map[string]string{"reason": reason}, nil)
}

func (c *Client) Resume(ctx context.Context) error {
	return c.doJSON(ctx, http.MethodPost, "/admin/resume", nil, nil)
}

func (c *Client) AddAllowedHost(ctx context.Context, host string) error {
	return c.doJSON(ctx, http.MethodPost, "/admin/allowed-hosts", map[string]string{"host": host}, nil)
}

func (c *Client) DiscoverWindows(ctx context.Context) ([]DiscoveredWindow, error) {
	var resp struct {
		Windows []DiscoveredWindow `json:"windows"`
	}
	err := c.doJSON(ctx, http.MethodGet, "/admin/windows/discover", nil, &resp)
	return resp.Windows, err
}

func (c *Client) GetOAuthState(ctx context.Context) (OAuthState, error) {
	var st OAuthState
	err := c.doJSON(ctx, http.MethodGet, "/admin/oauth/state", nil, &st)
	if st.Sessions == nil {
		st.Sessions = []OAuthSession{}
	}
	return st, err
}

func (c *Client) RotateOAuthPasscode(ctx context.Context) (OAuthState, error) {
	var st OAuthState
	err := c.doJSON(ctx, http.MethodPost, "/admin/oauth/rotate-passcode", map[string]string{}, &st)
	if st.Sessions == nil {
		st.Sessions = []OAuthSession{}
	}
	return st, err
}

func (c *Client) RevokeOAuthSession(ctx context.Context, tokenID string) error {
	return c.doJSON(ctx, http.MethodPost, "/admin/oauth/revoke", map[string]string{"token_id": tokenID}, nil)
}

func (c *Client) GetDeviceTrustState(ctx context.Context) (DeviceTrustState, error) {
	var st DeviceTrustState
	err := c.doJSON(ctx, http.MethodGet, "/admin/devices/state", nil, &st)
	if st.Pending == nil {
		st.Pending = []PendingApproval{}
	}
	if st.Trusted == nil {
		st.Trusted = []TrustedDevice{}
	}
	return st, err
}

func (c *Client) ApproveDevice(ctx context.Context, approvalID string) (DeviceTrustState, error) {
	var resp struct {
		State DeviceTrustState `json:"state"`
	}
	err := c.doJSON(ctx, http.MethodPost, "/admin/devices/approve", map[string]string{"approval_id": approvalID}, &resp)
	if resp.State.Pending == nil {
		resp.State.Pending = []PendingApproval{}
	}
	if resp.State.Trusted == nil {
		resp.State.Trusted = []TrustedDevice{}
	}
	return resp.State, err
}

func (c *Client) DenyDevice(ctx context.Context, approvalID string) (DeviceTrustState, error) {
	var resp struct {
		State DeviceTrustState `json:"state"`
	}
	err := c.doJSON(ctx, http.MethodPost, "/admin/devices/deny", map[string]string{"approval_id": approvalID}, &resp)
	if resp.State.Pending == nil {
		resp.State.Pending = []PendingApproval{}
	}
	if resp.State.Trusted == nil {
		resp.State.Trusted = []TrustedDevice{}
	}
	return resp.State, err
}

func (c *Client) RemoveTrustedDevice(ctx context.Context, deviceKey string) (DeviceTrustState, error) {
	var resp struct {
		State DeviceTrustState `json:"state"`
	}
	err := c.doJSON(ctx, http.MethodPost, "/admin/devices/remove", map[string]string{"device_key": deviceKey}, &resp)
	if resp.State.Pending == nil {
		resp.State.Pending = []PendingApproval{}
	}
	if resp.State.Trusted == nil {
		resp.State.Trusted = []TrustedDevice{}
	}
	return resp.State, err
}

func (c *Client) RenameTrustedDevice(ctx context.Context, deviceKey, alias string) (DeviceTrustState, error) {
	var resp struct {
		State DeviceTrustState `json:"state"`
	}
	err := c.doJSON(ctx, http.MethodPost, "/admin/devices/rename", map[string]string{
		"device_key": deviceKey,
		"alias":      alias,
	}, &resp)
	if resp.State.Pending == nil {
		resp.State.Pending = []PendingApproval{}
	}
	if resp.State.Trusted == nil {
		resp.State.Trusted = []TrustedDevice{}
	}
	return resp.State, err
}

func (c *Client) GetAuditDates(ctx context.Context) (AuditDatesResponse, error) {
	var resp AuditDatesResponse
	err := c.doJSON(ctx, http.MethodGet, "/admin/audit/dates", nil, &resp)
	if resp.Dates == nil {
		resp.Dates = []AuditDateEntry{}
	}
	return resp, err
}

func (c *Client) RecentAudit(ctx context.Context, limit int, module, decision string) ([]AuditEvent, error) {
	return c.RecentAuditByDate(ctx, "", limit, module, decision)
}

func (c *Client) RecentAuditByDate(ctx context.Context, date string, limit int, module, decision string) ([]AuditEvent, error) {
	q := url.Values{}
	if limit > 0 {
		q.Set("limit", fmt.Sprintf("%d", limit))
	}
	if module != "" {
		q.Set("module", module)
	}
	if decision != "" {
		q.Set("decision", decision)
	}
	if strings.TrimSpace(date) != "" {
		q.Set("date", strings.TrimSpace(date))
	}
	var resp struct {
		Events []AuditEvent `json:"events"`
	}
	err := c.doJSON(ctx, http.MethodGet, "/admin/audit/recent?"+q.Encode(), nil, &resp)
	if resp.Events == nil {
		resp.Events = []AuditEvent{}
	}
	return resp.Events, err
}

func (c *Client) RecentChanges(ctx context.Context, limit int) ([]FileChangeRecord, error) {
	q := url.Values{}
	if limit > 0 {
		q.Set("limit", fmt.Sprintf("%d", limit))
	}
	var resp struct {
		Changes []FileChangeRecord `json:"changes"`
	}
	err := c.doJSON(ctx, http.MethodGet, "/admin/changes/recent?"+q.Encode(), nil, &resp)
	if resp.Changes == nil {
		resp.Changes = []FileChangeRecord{}
	}
	return resp.Changes, err
}

func (c *Client) GetChangeDiff(ctx context.Context, changeID string) (FileChangeDiff, error) {
	q := url.Values{}
	q.Set("id", changeID)
	var diff FileChangeDiff
	err := c.doJSON(ctx, http.MethodGet, "/admin/changes/diff?"+q.Encode(), nil, &diff)
	if diff.Lines == nil {
		diff.Lines = []DiffLine{}
	}
	return diff, err
}

func (c *Client) RollbackChange(ctx context.Context, changeID string) (RollbackResult, error) {
	var res RollbackResult
	err := c.doJSON(ctx, http.MethodPost, "/admin/changes/rollback", map[string]string{"id": changeID}, &res)
	return res, err
}

func (c *Client) ReviewChange(ctx context.Context, changeID string, reviewed bool) (ReviewResult, error) {
	var res ReviewResult
	err := c.doJSON(ctx, http.MethodPost, "/admin/changes/review", map[string]interface{}{
		"id":       changeID,
		"reviewed": reviewed,
	}, &res)
	return res, err
}

func (c *Client) ReviewAllChanges(ctx context.Context) (ReviewAllResult, error) {
	var res ReviewAllResult
	err := c.doJSON(ctx, http.MethodPost, "/admin/changes/review-all", map[string]string{}, &res)
	return res, err
}

func (c *Client) ListTrash(ctx context.Context) ([]TrashItem, error) {
	var resp struct {
		Items []TrashItem `json:"items"`
	}
	err := c.doJSON(ctx, http.MethodGet, "/admin/trash/list", nil, &resp)
	if resp.Items == nil {
		resp.Items = []TrashItem{}
	}
	return resp.Items, err
}

func (c *Client) RestoreTrash(ctx context.Context, trashPath string) (TrashRestoreResult, error) {
	var res TrashRestoreResult
	err := c.doJSON(ctx, http.MethodPost, "/admin/trash/restore", map[string]string{"trash_path": trashPath}, &res)
	return res, err
}

func (c *Client) DeleteTrash(ctx context.Context, trashPath string) (TrashDeleteResult, error) {
	var res TrashDeleteResult
	err := c.doJSON(ctx, http.MethodPost, "/admin/trash/delete", map[string]string{"trash_path": trashPath}, &res)
	return res, err
}

func (c *Client) EmptyTrash(ctx context.Context) (TrashEmptyResult, error) {
	var res TrashEmptyResult
	err := c.doJSON(ctx, http.MethodPost, "/admin/trash/empty", map[string]string{}, &res)
	return res, err
}

type VisionReloadResult struct {
	Configured bool   `json:"configured"`
	Provider   string `json:"provider"`
	BaseURL    string `json:"base_url"`
	Model      string `json:"model"`
	HasAPIKey  bool   `json:"has_api_key"`
}

type VisionTestRequest struct {
	Provider string `json:"provider"`
	BaseURL  string `json:"base_url"`
	APIKey   string `json:"api_key"`
	Model    string `json:"model"`
}

type VisionTestResult struct {
	OK         bool    `json:"ok"`
	Configured bool    `json:"configured"`
	Provider   string  `json:"provider"`
	BaseURL    string  `json:"base_url"`
	Model      string  `json:"model"`
	LatencyMs  float64 `json:"latency_ms"`
	Analysis   string  `json:"analysis"`
	Error      string  `json:"error"`
}

func (c *Client) ReloadVisionBridge(ctx context.Context) (VisionReloadResult, error) {
	var res VisionReloadResult
	err := c.doJSON(ctx, http.MethodPost, "/admin/vision/reload", map[string]any{}, &res)
	return res, err
}

func (c *Client) TestVisionBridge(ctx context.Context, req VisionTestRequest) (VisionTestResult, error) {
	var res VisionTestResult
	err := c.doJSON(ctx, http.MethodPost, "/admin/vision/test", req, &res)
	return res, err
}

type VisionModelItem struct {
	ID           string `json:"id"`
	Label        string `json:"label"`
	VisionLikely bool   `json:"vision_likely"`
}

type VisionModelsResult struct {
	OK         bool              `json:"ok"`
	Configured bool              `json:"configured"`
	Provider   string            `json:"provider"`
	BaseURL    string            `json:"base_url"`
	Models     []VisionModelItem `json:"models"`
	TotalCount int               `json:"total_count"`
	Error      string            `json:"error"`
}

func (c *Client) ListVisionModels(ctx context.Context, req VisionTestRequest) (VisionModelsResult, error) {
	var res VisionModelsResult
	err := c.doJSON(ctx, http.MethodPost, "/admin/vision/models", req, &res)
	if res.Models == nil {
		res.Models = []VisionModelItem{}
	}
	return res, err
}

func (c *Client) SetUITheme(ctx context.Context, theme string) error {
	var res map[string]string
	return c.doJSON(ctx, http.MethodPost, "/admin/ui-theme", map[string]string{"theme": theme}, &res)
}

func (c *Client) StreamAudit(
	ctx context.Context,
	onAudit func(AuditEvent),
	onHealth func(HealthSnapshot),
	onDeviceEvent func(DeviceApprovalEvent),
) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.baseURL+"/admin/audit/stream", nil)
	if err != nil {
		return err
	}
	req.Header.Set("X-Admin-Secret", c.secret)
	req.Header.Set("Accept", "text/event-stream")

	streamClient := &http.Client{Timeout: 0}
	resp, err := streamClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("audit stream failed with status %d", resp.StatusCode)
	}

	scanner := bufio.NewScanner(resp.Body)
	scanner.Buffer(make([]byte, 0, 64*1024), 1024*1024)
	eventType := ""
	var dataLines []string

	flush := func() {
		if len(dataLines) == 0 {
			eventType = ""
			return
		}
		payload := strings.Join(dataLines, "\n")
		switch eventType {
		case "audit":
			var ev AuditEvent
			if json.Unmarshal([]byte(payload), &ev) == nil && onAudit != nil {
				onAudit(ev)
			}
		case "health":
			var snap HealthSnapshot
			if json.Unmarshal([]byte(payload), &snap) == nil && onHealth != nil {
				onHealth(snap)
			}
		case "device_approval":
			var devEv DeviceApprovalEvent
			if json.Unmarshal([]byte(payload), &devEv) == nil && onDeviceEvent != nil {
				onDeviceEvent(devEv)
			}
		}
		eventType = ""
		dataLines = nil
	}

	for scanner.Scan() {
		line := scanner.Text()
		if line == "" {
			flush()
			continue
		}
		if strings.HasPrefix(line, ":") {
			continue
		}
		if strings.HasPrefix(line, "event:") {
			eventType = strings.TrimSpace(strings.TrimPrefix(line, "event:"))
		} else if strings.HasPrefix(line, "data:") {
			dataLines = append(dataLines, strings.TrimSpace(strings.TrimPrefix(line, "data:")))
		}
	}
	return scanner.Err()
}


// --- M2 Automation Workflow Tasks ---

type AutomationInputState struct {
	HeldKeys         []string `json:"held_keys"`
	HeldMouseButtons []string `json:"held_mouse_buttons"`
}

type AutomationInputLock struct {
	Locked      bool    `json:"locked"`
	OwnerTaskID string  `json:"owner_task_id"`
	OwnerLabel  string  `json:"owner_label"`
	AcquiredAt  float64 `json:"acquired_at"`
	WaiterCount int     `json:"waiter_count"`
}

type AutomationSafetySnapshot struct {
	ActiveTaskCount int                  `json:"active_task_count"`
	InputState      AutomationInputState `json:"input_state"`
	InputLock       AutomationInputLock  `json:"input_lock"`
}

type WorkflowStep struct {
	StepID             string                 `json:"step_id"`
	Name               string                 `json:"name"`
	Action             string                 `json:"action"`
	Params             map[string]interface{} `json:"params"`
	IdempotencyKey     string                 `json:"idempotency_key"`
	Irreversible       bool                   `json:"irreversible"`
	RiskLevel          string                 `json:"risk_level,omitempty"`
	ConfirmationReason string                 `json:"confirmation_reason,omitempty"`
	Verification       map[string]interface{} `json:"verification,omitempty"`
	MaxRetries         int                    `json:"max_retries"`
	TimeoutSec         float64                `json:"timeout_sec"`
	Verify             map[string]interface{} `json:"verify"`
	Status             string                 `json:"status"`
	Attempts           int                    `json:"attempts"`
	Result             map[string]interface{} `json:"result,omitempty"`
	Error              string                 `json:"error"`
	StartedAt          string                 `json:"started_at,omitempty"`
	FinishedAt         string                 `json:"finished_at,omitempty"`
}

type AgentPlanRecord struct {
	PlanID    string                 `json:"plan_id"`
	TaskID    string                 `json:"task_id"`
	Version   int                    `json:"version"`
	CreatedAt string                 `json:"created_at"`
	Plan      map[string]interface{} `json:"plan"`
}

type AgentTaskTrace struct {
	TaskID       string                 `json:"task_id"`
	Task         WorkflowTask           `json:"task"`
	Plans        []AgentPlanRecord      `json:"plans"`
	EventCount   int                    `json:"event_count"`
	Events       []WorkflowTaskEvent    `json:"events"`
	AgentContext map[string]interface{} `json:"agent_context"`
}

type WorkflowTaskEvent struct {
	ID        int                    `json:"id"`
	TaskID    string                 `json:"task_id"`
	Timestamp string                 `json:"timestamp"`
	Level     string                 `json:"level"`
	EventType string                 `json:"event_type"`
	Message   string                 `json:"message"`
	Payload   map[string]interface{} `json:"payload"`
}

type WorkflowTask struct {
	TaskID           string                 `json:"task_id"`
	Name             string                 `json:"name"`
	TaskType         string                 `json:"task_type"`
	Status           string                 `json:"status"`
	Progress         float64                `json:"progress"`
	Message          string                 `json:"message"`
	CurrentStepIndex int                    `json:"current_step_index"`
	StepCount        int                    `json:"step_count"`
	CreatedAt        string                 `json:"created_at"`
	UpdatedAt        string                 `json:"updated_at"`
	Error            string                 `json:"error,omitempty"`
	Metadata         map[string]interface{} `json:"metadata,omitempty"`
	Steps            []WorkflowStep         `json:"steps,omitempty"`
	Events           []WorkflowTaskEvent    `json:"events,omitempty"`
}

type WorkflowTemplate struct {
	WorkflowID  string            `json:"workflow_id"`
	Name        string            `json:"name"`
	Description string            `json:"description"`
	TaskType    string            `json:"task_type"`
	ParamSchema map[string]string `json:"param_schema"`
}

type AutomationTasksResponse struct {
	Count      int                      `json:"count"`
	Tasks      []WorkflowTask           `json:"tasks"`
	Workflows  []WorkflowTemplate       `json:"workflows"`
	Automation AutomationSafetySnapshot `json:"automation"`
}

func (c *Client) ListAutomationTasks(ctx context.Context, status string, limit int) (AutomationTasksResponse, error) {
	if limit <= 0 {
		limit = 50
	}
	q := url.Values{}
	q.Set("limit", fmt.Sprintf("%d", limit))
	if strings.TrimSpace(status) != "" {
		q.Set("status", strings.TrimSpace(status))
	}
	var res AutomationTasksResponse
	err := c.doJSON(ctx, http.MethodGet, "/admin/tasks?"+q.Encode(), nil, &res)
	if res.Tasks == nil {
		res.Tasks = []WorkflowTask{}
	}
	if res.Workflows == nil {
		res.Workflows = []WorkflowTemplate{}
	}
	if res.Automation.InputState.HeldKeys == nil {
		res.Automation.InputState.HeldKeys = []string{}
	}
	if res.Automation.InputState.HeldMouseButtons == nil {
		res.Automation.InputState.HeldMouseButtons = []string{}
	}
	return res, err
}

func (c *Client) GetAutomationTaskDetail(ctx context.Context, taskID string, includeEvents bool) (WorkflowTask, error) {
	q := url.Values{}
	if includeEvents {
		q.Set("include_events", "true")
	} else {
		q.Set("include_events", "false")
	}
	var res WorkflowTask
	err := c.doJSON(ctx, http.MethodGet, "/admin/tasks/"+url.PathEscape(strings.TrimSpace(taskID))+"?"+q.Encode(), nil, &res)
	if res.Steps == nil {
		res.Steps = []WorkflowStep{}
	}
	if res.Events == nil {
		res.Events = []WorkflowTaskEvent{}
	}
	return res, err
}

func (c *Client) CancelAutomationTask(ctx context.Context, taskID, reason string) (WorkflowTask, error) {
	var res WorkflowTask
	body := map[string]interface{}{"reason": strings.TrimSpace(reason)}
	err := c.doJSON(ctx, http.MethodPost, "/admin/tasks/"+url.PathEscape(strings.TrimSpace(taskID))+"/cancel", body, &res)
	if res.Steps == nil {
		res.Steps = []WorkflowStep{}
	}
	return res, err
}

func (c *Client) ResumeAutomationTask(ctx context.Context, taskID string, confirmIrreversible bool) (WorkflowTask, error) {
	var res WorkflowTask
	body := map[string]interface{}{"confirm_irreversible": confirmIrreversible}
	err := c.doJSON(ctx, http.MethodPost, "/admin/tasks/"+url.PathEscape(strings.TrimSpace(taskID))+"/resume", body, &res)
	if res.Steps == nil {
		res.Steps = []WorkflowStep{}
	}
	return res, err
}

func (c *Client) RunAutomationWorkflow(ctx context.Context, workflowID string, params map[string]interface{}) (WorkflowTask, error) {
	var res WorkflowTask
	if params == nil {
		params = map[string]interface{}{}
	}
	body := map[string]interface{}{
		"workflow_id": strings.TrimSpace(workflowID),
		"params":      params,
	}
	err := c.doJSON(ctx, http.MethodPost, "/admin/workflows/run", body, &res)
	if res.Steps == nil {
		res.Steps = []WorkflowStep{}
	}
	return res, err
}

func (c *Client) GetAutomationTaskTrace(ctx context.Context, taskID string, limit int, phase string) (AgentTaskTrace, error) {
	if limit <= 0 {
		limit = 100
	}
	q := url.Values{}
	q.Set("limit", fmt.Sprintf("%d", limit))
	if strings.TrimSpace(phase) != "" {
		q.Set("phase", strings.TrimSpace(phase))
	}
	var res AgentTaskTrace
	err := c.doJSON(ctx, http.MethodGet, "/admin/tasks/"+url.PathEscape(strings.TrimSpace(taskID))+"/trace?"+q.Encode(), nil, &res)
	if res.Plans == nil {
		res.Plans = []AgentPlanRecord{}
	}
	if res.Events == nil {
		res.Events = []WorkflowTaskEvent{}
	}
	if res.Task.Steps == nil {
		res.Task.Steps = []WorkflowStep{}
	}
	return res, err
}

func (c *Client) ConfirmAutomationAction(ctx context.Context, taskID, stepID string, approve bool, reason string) (WorkflowTask, error) {
	var res WorkflowTask
	body := map[string]interface{}{
		"step_id": strings.TrimSpace(stepID),
		"approve": approve,
		"reason":  strings.TrimSpace(reason),
	}
	err := c.doJSON(ctx, http.MethodPost, "/admin/tasks/"+url.PathEscape(strings.TrimSpace(taskID))+"/confirm", body, &res)
	if res.Steps == nil {
		res.Steps = []WorkflowStep{}
	}
	return res, err
}

// --- Optional Game Acceleration Add-ons (DXGI / OpenCV / ONNX Runtime) ---

type GameAddonItem struct {
	ID              string   `json:"id"`
	Name            string   `json:"name"`
	Badge           string   `json:"badge"`
	Category        string   `json:"category"`
	Description     string   `json:"description"`
	Packages        []string `json:"packages"`
	ApproxSizeHint  string   `json:"approx_size_hint"`
	Installed       bool     `json:"installed"`
	Enabled         bool     `json:"enabled"`
	Active          bool     `json:"active"`
	Version         string   `json:"version"`
	Status          string   `json:"status"`
	Installing      bool     `json:"installing"`
	CanCancel       bool     `json:"can_cancel"`
	ProgressMessage string   `json:"progress_message"`
	LastError       string   `json:"last_error"`
	Logs            []string `json:"logs"`
	UpdatedAt       float64  `json:"updated_at"`
}

type GameAddonsStatus struct {
	Addons        []GameAddonItem `json:"addons"`
	AnyInstalling bool            `json:"any_installing"`
	PythonExe     string          `json:"python_exe"`
	PipCacheDir   string          `json:"pip_cache_dir"`
}

type GameAddonActionResult struct {
	OK               bool             `json:"ok"`
	Error            string           `json:"error,omitempty"`
	Started          bool             `json:"started,omitempty"`
	Cancelled        bool             `json:"cancelled,omitempty"`
	AlreadyInstalled bool             `json:"already_installed,omitempty"`
	NeedsInstall     bool             `json:"needs_install,omitempty"`
	AddonID          string           `json:"addon_id"`
	Message          string           `json:"message"`
	Addon            GameAddonItem    `json:"addon"`
	Status           GameAddonsStatus `json:"status"`
}

func normalizeGameAddonsStatus(st *GameAddonsStatus) {
	if st.Addons == nil {
		st.Addons = []GameAddonItem{}
	}
	for i := range st.Addons {
		if st.Addons[i].Packages == nil {
			st.Addons[i].Packages = []string{}
		}
		if st.Addons[i].Logs == nil {
			st.Addons[i].Logs = []string{}
		}
	}
}

func (c *Client) GetGameAddonsStatus(ctx context.Context) (GameAddonsStatus, error) {
	var res GameAddonsStatus
	err := c.doJSON(ctx, http.MethodGet, "/admin/game/addons", nil, &res)
	normalizeGameAddonsStatus(&res)
	return res, err
}

func (c *Client) InstallGameAddon(ctx context.Context, addonID string, enableAfter bool, useChinaMirror bool) (GameAddonActionResult, error) {
	var res GameAddonActionResult
	body := map[string]interface{}{
		"addon_id":         strings.TrimSpace(addonID),
		"enable_after":     enableAfter,
		"use_china_mirror": useChinaMirror,
	}
	err := c.doJSON(ctx, http.MethodPost, "/admin/game/addons/install", body, &res)
	normalizeGameAddonsStatus(&res.Status)
	if res.Addon.Packages == nil {
		res.Addon.Packages = []string{}
	}
	if res.Addon.Logs == nil {
		res.Addon.Logs = []string{}
	}
	return res, err
}

func (c *Client) ToggleGameAddon(ctx context.Context, addonID string, enabled bool) (GameAddonActionResult, error) {
	var res GameAddonActionResult
	body := map[string]interface{}{
		"addon_id": strings.TrimSpace(addonID),
		"enabled":  enabled,
	}
	err := c.doJSON(ctx, http.MethodPost, "/admin/game/addons/toggle", body, &res)
	normalizeGameAddonsStatus(&res.Status)
	if res.Addon.Packages == nil {
		res.Addon.Packages = []string{}
	}
	if res.Addon.Logs == nil {
		res.Addon.Logs = []string{}
	}
	return res, err
}

func (c *Client) CancelGameAddon(ctx context.Context, addonID string) (GameAddonActionResult, error) {
	var res GameAddonActionResult
	body := map[string]interface{}{
		"addon_id": strings.TrimSpace(addonID),
	}
	err := c.doJSON(ctx, http.MethodPost, "/admin/game/addons/cancel", body, &res)
	normalizeGameAddonsStatus(&res.Status)
	if res.Addon.Packages == nil {
		res.Addon.Packages = []string{}
	}
	if res.Addon.Logs == nil {
		res.Addon.Logs = []string{}
	}
	return res, err
}
