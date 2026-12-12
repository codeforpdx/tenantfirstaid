# Tenant First Aid - Architecture Documentation

## Overview

Tenant First Aid is a chatbot application that provides legal information related to housing and eviction in Oregon. The system uses a Retrieval-Augmented Generation (RAG) architecture to provide accurate, contextual responses based on Oregon housing law documents. The LangChain framework is used to abstract models and agents.

The application follows a modern web architecture with a Flask-based Python backend serving a React frontend, deployed on Digital Ocean infrastructure.

```mermaid
graph TB
    subgraph "Client"
        Frontend[React Frontend<br/>Vite + TypeScript]
    end

    subgraph "Backend Services"
        API[Flask API Server<br/>Python]
    end

    subgraph "AI/ML Services"
        subgraph "LangChain"
            Gemini[Google Gemini 2.5 Pro<br/>LLM]
            RAG[Vertex AI RAG<br/>Document Retrieval]
            Corpus[RAG Corpus<br/>Oregon Housing Law]
        end
    end

    subgraph "Infrastructure"
        Nginx[Nginx<br/>Reverse Proxy]
        DO[Digital Ocean<br/>Ubuntu 24.04 LTS]
        Systemd[Systemd Service<br/>Process Management]
    end

    Frontend --> API
    API --> Session
    API --> Gemini
    Gemini --> RAG
    RAG --> Corpus
    Nginx --> API
    DO --> Nginx
    Systemd --> API

    style Frontend fill:#61dafb
    style API fill:#0d47a1
    style Gemini fill:#4285f4
    style RAG fill:#4285f4
```

## Backend

The backend documentation now lives in the **Backend Guide**, built with
[Great Docs](https://posit-dev.github.io/great-docs/). The narrative source is in
[backend/developer_guide/](backend/developer_guide/), and the symbol-level API reference
(classes, functions, and signatures) is generated from the code's docstrings into
the same site. Build both with `mise run docs` from `backend/`, then open
`backend/great-docs/_site/index.html`.

The guide is organized into short, topic-scoped chapters with audience-oriented
reading paths (new reader, backend contributor, corpus operator):

**Architecture**

- System Overview
- Backend Overview — package layout, endpoints, technology stack
- RAG & Document Retrieval — agent, tools, entry points, query pipeline
- Streaming Responses — response chunk types and stream mechanics
- Conversation Management — multi-turn state and location context

**Operations**

- Configuration & Logging — environment variables and log setup
- Corpus Ingestion — how documents become a Vertex AI Search datastore
- Command Reference — every `mise run` task

## Frontend

### Overview

The frontend is a modern React application built with TypeScript and Vite. It provides a clean, accessible chat interface for users to interact with the legal advice chatbot.

**Client-Side Message Persistence:** `useMessages` accepts an optional `storageKey`. Chat and letter pages supply one only on devices marked private (`usePrivateStorageKey`), because browsers restore a closed tab's `sessionStorage` on reopen; public devices keep messages in memory only. When given, the hook restores messages from `sessionStorage` and persists completed conversation history so it survives refresh. The persistence effect skips writes while the persistable message subset is unchanged, so incomplete streaming updates do not re-serialize or rewrite unchanged history. A chat reply that ends without `end_of_stream` but with visible text is still saved; a cut-off letter is not, so a refresh generates it again. On restore, a trailing unanswered user question receives a UI-only interruption notice (chat and letter), excluded from storage and backend history. On letter restore, a completed letter (the reply to the prompt) suppresses regeneration and the generation dialog; without one, only the prompt is kept and the letter is generated again. A restored letter is also regenerated when the current issue description is non-empty and the prompt built from it differs from the stored one. Chat keeps one conversation per tab (`chat_messages`) that continues across location changes; letter keys include jurisdiction and referring org (`letter_messages:<jurisdiction>,<org>`), and the letter page remounts when its key changes, which aborts in-flight requests. Clear also aborts them and removes all stored chat and letter history, like the page reload it replaced.

**Device Privacy:** Every tab starts as a public device; there is no prompt. `devicePrivacy.ts` keeps the type in `sessionStorage` and re-renders its users when it changes (`useDevicePrivacy`). `DevicePrivacyGuard` stays mounted at the root. On public devices, five minutes without user activity on a chat or letter page, or on any page while an issue description is filled in, opens a 120-second warning, which keeps running across route navigation once started. The deadline counts from the last activity, so a tab that wakes from sleep past it is cleared at once, even if input or Cancel arrives before the timer. No idle clearing runs on private devices. If the warning expires, the guard clears the origin's `sessionStorage` (it is per-origin, so other sites are unaffected), then attempts to close the page and redirects to the home page when the browser blocks scripted closing. `DeviceTypeControl` in the message window shows the type and switches it, and is disabled while a reply streams. Switching to private keeps the current conversation and starts saving it. Switching to public asks for confirmation (`Modal`), then clears all of the origin's `sessionStorage` and reloads, so a later user can't switch back to reveal an earlier conversation.

### Directory/File Structure

```
frontend/
├── src/
│   ├── App.tsx                     # Main application component with routing logic
│   ├── Chat.tsx                    # Chat page component
│   ├── Letter.tsx                  # Letter page component
│   ├── About.tsx                   # About page
│   ├── Disclaimer.tsx              # Legal disclaimer
│   ├── PrivacyPolicy.tsx           # Privacy policy
│   ├── Referrals.tsx               # Renders legal aid organizations from generated/referrals.ts
│   ├── main.tsx                    # Application entry point
│   ├── style.css                   # Global styles
│   ├── contexts/                   # React Contexts
│   │   └── HousingContext.tsx      # Housing context for chat/letter generation
│   ├── hooks/                      # Custom React hooks
│   │   ├── useIsMobile.tsx         # Checking mobile state
│   │   ├── useMessages.tsx         # Message handling + persistence logic
│   │   ├── useHousingContext.tsx   # Custom hook for housing context
│   │   └── useLetterContent.tsx    # State management for letter generation
│   ├── generated/                  # Auto-generated frontend data (gitignored)
│   │   └── referrals.ts            # Validated referral catalog bundled by Vite
│   ├── types/                      # Auto-generated TypeScript types (gitignored) — do not edit manually, re-run `mise run //frontend:generate-frontend-assets` to regenerate (this splices the backend's `uv` onto the frontend's `PATH`)
│   │   └── models.ts                  # All exported types: ResponseChunk, Location, OregonCity, UsaState, chunk interfaces
│   ├── layouts/                    # Layouts
│   │   └── PageLayout.tsx          # Layout for pages
│   ├── pages/
│   │   ├── Chat/                   # Chat page components
│   │   │   ├── components/
│   │   │   │   ├── ChatDisclaimer.tsx # Disclaimer for Chat page
│   │   │   │   ├── InitializationForm.tsx # Context information from user
│   │   │   │   ├── ExportMessagesButton.tsx # Chat export
│   │   │   │   ├── InputField.tsx      # Message input
│   │   │   │   ├── FeedbackModal.tsx   # Feedback modal
│   │   │   │   ├── MessageContent.tsx  # Message display
│   │   │   │   └── MessageWindow.tsx   # Chat window
│   │   │   └── utils/
│   │   │       ├── exportHelper.ts     # Export functionality
│   │   │       ├── feedbackHelper.ts   # Feedback functionality
│   │   │       └── streamHelper.ts     # Stream functionality
│   │   ├──Letter/               # Letter page components
│   │   │   ├── components/
│   │   │   │   ├── LetterDisclaimer.tsx # Disclaimer for Letter page
│   │   │   │   └── LetterGenerationDialog.tsx # Letter page dialog
│   │   │   └── utils/
│   │   │       └── letterHelper.ts     # Letter generation functionality
│   │   └── LoadingPage.tsx             # Loading component for routes
│   ├── shared/                     # Shared components and utils
│   │   ├── types/
│   │   │   └── messages.ts         # Frontend shared types for messages
│   │   ├── components/
│   │   │   ├── Navbar/
│   │   │   │   ├── Sidebar.tsx     # Navigation for mobile
│   │   │   │   ├── Navbar.tsx      # Navigation
│   │   │   │   └── NavbarMenuButton.tsx # Navigation component
│   │   │   ├── BackLink.tsx        # Navigation component
│   │   │   ├── BeaverIcon.tsx      # Oregon-themed icon
│   │   │   ├── DevicePrivacyGuard.tsx # Idle session clearing on public devices
│   │   │   ├── DeviceTypeControl.tsx # Shows and switches the device type
│   │   │   ├── Modal.tsx # Native modal dialog used by the idle warning and device switch
│   │   │   ├── DisclaimerLayout.tsx  # Layout for disclaimer components
│   │   │   ├── FeatureSnippet.tsx  # Features and references component
│   │   │   ├── FeaturesPanel.tsx   # Collapsible Features sidebar
│   │   │   ├── MessageContainer.tsx  # Layout for main UI component
│   │   │   ├── PageSection.tsx     # Layout static page sections component
│   │   │   ├── SafeMarkdown.tsx    # Safe markdown renderer
│   │   │   └── TenantFirstAidLogo.tsx # Application logo
│   │   ├── constants/
│   │   │   └── constants.ts        # File of constants
│   │   └── utils/
│   │       ├── buildLocationPrefix.ts # Helper function for location prefix
│   │       ├── scrolling.ts        # Helper function for window scrolling
│   │       ├── devicePrivacy.ts    # Device type store and hooks
│   │       ├── formatLocation.ts   # Formats OregonCity/UsaState into a display string (e.g. "Portland, OR")
│   │       ├── reloadPage.ts       # Wrapper around window.location.reload()
│   │       └── storage.ts          # Error-safe sessionStorage read/write/remove helpers
│   └── tests/                     # Testing suite
│   │   ├── components/            # Component testing
│   │   │   ├── About.test.tsx     # About component testing
│   │   │   ├── FeaturesPanel.test.tsx # FeaturesPanel toggle testing
│   │   │   ├── ChatDisclaimer.test.tsx # ChatDisclaimer component testing
│   │   │   ├── DevicePrivacyGuard.test.tsx # DevicePrivacyGuard component testing
│   │   │   ├── DeviceTypeControl.test.tsx # DeviceTypeControl component testing
│   │   │   ├── HousingContext.test.tsx # HousingContext component testing
│   │   │   ├── InitializationForm.test.tsx # InitializationForm component testing
│   │   │   ├── Letter.test.tsx    # Letter component testing
│   │   │   ├── LetterDisclaimer.test.tsx # LetterDisclaimer component testing
│   │   │   ├── LoadingPage.test.tsx # LoadingPage component testing
│   │   │   ├── MessageContainer.test.tsx # MessageContainer component testing
│   │   │   ├── MessageContent.test.tsx # MessageContent component testing
│   │   │   ├── MessagePersistence.test.tsx # Chat message sessionStorage persistence testing
│   │   │   ├── MessageWindow.test.tsx # MessageWindow component testing
│   │   │   ├── PageLayout.test.tsx # PageLayout component testing
│   │   │   └── PageSection.test.tsx # PageSection component testing
│   │   ├── hooks/                 # Hook testing
│   │   │   ├── useLetterContent.test.tsx # useLetterContent testing
│   │   │   └── useMessages.test.ts # useMessages testing
│   │   └── utils/                  # Utility function testing
│   │       ├── exportHelper.test.ts # exportHelper testing
│   │       ├── feedbackHelper.test.ts # feedbackHelper testing
│   │       ├── letterHelper.test.ts # letterHelper testing
│   │       ├── sanitizeText.test.ts # sanitizeText testing
│   │       ├── streamHelper.test.ts # streamHelper testing
│   │       └── formatLocation.test.ts # formatLocation testing
├── public/
│   └── favicon.svg                 # Site favicon
├── package.json                    # Dependencies and scripts
├── vite.config.ts                  # Vite configuration
├── vitest.config.ts                # Vitest configuration
├── tsconfig.json                   # TypeScript configuration
└── eslint.config.js                # ESLint configuration
```

### Framework

**Core Technologies:**

- **React 19.0.0**: Component-based UI library
- **TypeScript 5.7.2**: Type-safe JavaScript
- **Vite 6.3.1**: Fast build tool and dev server
- **Tailwind CSS 4.1.6**: Utility-first CSS framework

**State Management:**

- **React Query (@tanstack/react-query)**: Server state management
- **React Router DOM**: Client-side routing
- **React Context**: Application-wide state

**Frontend Architecture:**

```mermaid
graph TB
    subgraph "Application Layer"
        App[App.tsx<br/>Router Setup]
        Routes[Route Components]
    end

    subgraph "State Management"
        Context[SessionContext<br/>Global State]
        Hooks[Custom Hooks<br/>Business Logic]
        ReactQuery[React Query<br/>Server State]
    end

    subgraph "UI Components"
        Pages[Page Components]
        Shared[Shared Components]
        ChatComponents[Chat Components]
    end

    App --> Routes
    Routes --> Pages
    Pages --> ChatComponents
    Pages --> Shared
    Context --> Hooks
    Hooks --> ReactQuery
    ReactQuery --> API[Backend API]
```

## Deployment

For full deployment documentation — environments, CI/CD pipeline, secrets management, debugging, permissions, and observability — see [Deployment.md](Deployment.md).
